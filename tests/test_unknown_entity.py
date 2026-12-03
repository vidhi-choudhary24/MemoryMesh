"""Regression tests: a question that names an entity memory does not know is never answered with
another entity's facts. Questions that name no entity keep their cross-entity answers.
All tests use in-memory databases and the rule-based extractor (no AI).
"""
from unittest import mock

import pytest

from memorymesh import db, retrieval
from memorymesh.memory import ingest
from memorymesh.retrieval import ask, understand_question


@pytest.fixture
def conn():
    c = db.connect(":memory:")
    for text in ["Server A's database host is db-01.", "Server A uses Python 3.12 in production.",
                 "Server B uses Python 3.10 in staging.", "Alice is vegetarian."]:
        report = ingest(c, text, "Ops", "verified", "2026-01-01", mode="rules")
        assert not report.error
    yield c
    c.close()


def entities(answer):
    return sorted({r["entity_name"] for r in answer.facts})


def refused(answer, name):
    return answer.text == f"I have no memory about {name}. I won't guess." and answer.facts == []


# ---------------- Unknown entities: refused for every question type ----------------

@pytest.mark.parametrize("question", [
    "What is Server Z's database host?",                                            # current value
    "What was Server Z's database host on 2026-02-01?",                             # as-of
    "What did MemoryMesh know about Server Z's database host on 2026-02-01?",       # known-at
    "When did Server Z's database host change?",                                    # history
    "Is anything about Server Z waiting for review?",                               # review
    "What does Server Z use?",                                                      # no attribute
])
def test_unknown_server_is_refused_for_every_question_type(conn, question):
    answer = ask(conn, question)
    assert answer.query.unknown_entities == ["Server Z"] and answer.query.entity is None
    assert refused(answer, "Server Z")


def test_unknown_server_ever_question_says_no(conn):
    answer = ask(conn, "Has Server Z ever used database host db-01?")
    assert answer.text == "No. Nothing about Server Z has been recorded." and answer.facts == []


def test_lowercase_unknown_name(conn):
    assert refused(ask(conn, "what is server z's database host?"), "Server Z")


@pytest.mark.parametrize("question", ["Is Bob vegetarian?", "What is Bob's diet?", "Does Bob eat meat?"])
def test_unknown_person(conn, question):
    assert refused(ask(conn, question), "Bob")                                       # never Alice's diet


def test_similar_name_is_not_the_stored_entity(conn):
    assert refused(ask(conn, "What is Server AB's database host?"), "Server AB")


def test_unknown_name_with_digits_is_not_taken_as_the_value(conn):
    q = understand_question(conn, "Has Server A1 ever used database host db-01?")
    assert q.unknown_entities == ["Server A1"] and q.value_candidates == ["db-01"]
    assert ask(conn, "Has Server A1 ever used database host db-01?").text == \
        "No. Nothing about Server A1 has been recorded."
    assert understand_question(conn, "What is Service 9's database host?").unknown_entities == ["Service 9"]


def test_mixed_known_and_unknown_entities_are_refused(conn):
    answer = ask(conn, "Do Server A and Server Z use the same database host?")
    assert answer.facts == [] and answer.query.entity == "Server A"
    assert answer.text == ("I have no memory about Server Z. I won't guess. "
                           "Ask about Server A on its own to see what is recorded for it.")
    ever = ask(conn, "Have Server A or Server Z ever used database host db-01?")
    assert ever.facts == [] and ever.text.startswith("I have no memory about Server Z.")   # not "No."


def test_refusal_never_calls_the_ai(conn):
    with mock.patch.object(retrieval, "call_gemini") as ai:
        answer = ask(conn, "What is Server Z's database host?", use_ai=True)
    assert ai.call_count == 0 and answer.polished is False and refused(answer, "Server Z")


# ---------------- Known entities and normalised matching ----------------

def test_known_entity_is_unchanged(conn):
    answer = ask(conn, "What is Server A's database host?")
    assert answer.query.unknown_entities == [] and entities(answer) == ["Server A"]
    assert [r["value"] for r in answer.facts] == ["db-01"]
    scoped = ask(conn, "What Python version does Server A use in production?")
    assert [(r["scope"], r["value"]) for r in scoped.facts] == [("production", "3.12")]


@pytest.mark.parametrize("spelling", ["Server-A", "server_a", "SERVER A", "Server  A"])
def test_hyphen_underscore_and_case_are_normalised(conn, spelling):
    answer = ask(conn, f"What is {spelling}'s database host?")
    assert answer.query.entity == "Server A" and answer.query.unknown_entities == []
    assert [r["value"] for r in answer.facts] == ["db-01"]


def test_stored_entity_with_hyphen_is_matched(conn):
    ingest(conn, "Server-C uses Python 3.11 in production.", "Ops", "verified", "2026-01-01", mode="rules")
    name = db.entity_names(conn)
    stored = next(n for n in name if n.lower().replace("-", " ") == "server c")
    for spelling in ["Server C", "server-c", "Server_C"]:
        answer = ask(conn, f"What Python version does {spelling} use?")
        assert answer.query.entity == stored and [r["value"] for r in answer.facts] == ["3.11"]


def test_multiple_known_entities_keep_first_match(conn):
    answer = ask(conn, "What Python version do Server A and Server B use?")
    assert answer.query.entity == "Server A" and answer.query.unknown_entities == []
    assert entities(answer) == ["Server A"]


# ---------------- No explicit entity and vague references: cross-entity answers kept ----------------

@pytest.mark.parametrize("question,expected", [
    ("What is the database host?", ["Server A"]),
    ("Who is vegetarian?", ["Alice"]),
    ("What Python version is used in production?", ["Server A"]),
    ("What Python version is used?", ["Server A", "Server B"]),
    ("What is the server's database host?", ["Server A"]),                          # vague
    ("Which server uses database host db-01?", ["Server A"]),
])
def test_questions_without_a_named_entity_keep_cross_entity_answers(conn, question, expected):
    answer = ask(conn, question)
    assert answer.query.entity is None and answer.query.unknown_entities == []
    assert entities(answer) == expected


def test_review_question_without_an_entity(conn):
    ingest(conn, "Server A's database host is db-99.", "Forum", "verified", "2026-02-01", mode="rules")
    answer = ask(conn, "What is waiting for review?")
    assert answer.query.unknown_entities == [] and answer.text.startswith("1 item(s) are waiting")


def test_placeholder_entity_it_is_never_matched(conn):
    report = ingest(conn, "It uses Python 3.9 in production.", "Ops", "verified", "2026-01-02", mode="rules")
    assert report.outcomes[0].claim.entity == "it" and "it" in db.entity_names(conn)
    answer = ask(conn, "What Python version does it use in production?")
    assert answer.query.entity is None and answer.query.unknown_entities == []
    # answered like a question with no entity: the active value of every entity, and the "it" claim
    # only as an unresolved item (as before), never as the entity the question is about
    assert [(r["entity_name"], r["status"]) for r in answer.facts] == [("Server A", "active"),
                                                                      ("it", "pending_review")]
    assert answer.text.startswith("Current memory:\n- Server A (production)")


# ---------------- No false unknown names ----------------

@pytest.mark.parametrize("question", [
    "What Python version is used in production?",
    "Is Python 3.12 used in production?",
    "What did MemoryMesh know about the database host on 2026-02-01?",
    "Does Gemini extract the database host?",
    "Is Ubuntu the operating system?",
    "Was Windows Server the operating system in June?",
    "Is Production on Python 3.12?",
    "What is the Database Host?",
    "Is Staging on Python 3.10?",
    "Which server uses database host db-01?",
    "Has the database host db-01 been used?",
    "Is anyone vegetarian?",
    "Does the app use Python?",
    "What is the server's database host?",
])
def test_no_false_unknown_names(conn, question):
    assert understand_question(conn, question).unknown_entities == []


# ---------------- Follow-up: names listed after "and" / "or", and ordinary words after a type word ----------------

@pytest.mark.parametrize("question", ["Is Alice or Bob vegetarian?", "Is Bob or Alice vegetarian?",
                                      "Are Alice and Bob vegetarian?", "Is Alice, Bob or Carol vegetarian?"])
def test_mixed_question_is_refused_in_any_word_order(conn, question):
    with mock.patch.object(retrieval, "call_gemini") as ai:
        answer = ask(conn, question, use_ai=True)
    assert answer.query.entity == "Alice" and "Bob" in answer.query.unknown_entities
    assert answer.facts == [] and "vegetarian" not in answer.text                   # nothing about Alice either
    assert answer.text.startswith("I have no memory about Bob")
    assert answer.text.endswith("Ask about Alice on its own to see what is recorded for it.")
    assert ai.call_count == 0 and answer.polished is False


def test_two_unknown_listed_names_are_both_named(conn):
    answer = ask(conn, "Is Bob or Carol vegetarian?")
    assert answer.query.unknown_entities == ["Bob", "Carol"]
    assert refused(answer, "Bob and Carol")


@pytest.mark.parametrize("question", [
    "Is the server Ubuntu based?",
    "Is the server Ubuntu or Windows based?",
    "Does the app Python version matter?",
    "Is the service Production ready?",
    "Does Server A use Python 3.12 and Ubuntu?",
    "Is Server A on Python 3.12 or Python 3.11?",
])
def test_ordinary_words_are_not_unknown_names(conn, question):
    assert understand_question(conn, question).unknown_entities == []


def test_the_server_ubuntu_question_keeps_its_cross_entity_answer(conn):
    answer = ask(conn, "Is the server Ubuntu based?")
    assert answer.query.unknown_entities == [] and not answer.text.startswith("I have no memory about")


@pytest.mark.parametrize("question,name", [
    ("What is Server Z's database host?", "Server Z"),
    ("Who owns Project Apollo?", "Project Apollo"),
    ("What is the deadline for Project Apollo?", "Project Apollo"),
    ("What is Machine Atlas's operating system?", "Machine Atlas"),
])
def test_genuine_typed_names_are_still_detected(conn, question, name):
    answer = ask(conn, question)
    assert answer.query.unknown_entities == [name] and refused(answer, name)


def test_one_letter_names_are_detected_even_if_the_letter_is_an_ordinary_word():
    """'a' and 'i' are on the exclusion list, but 'Server A' / 'Server I' are still names."""
    c = db.connect(":memory:")
    ingest(c, "Alice is vegetarian.", "Ops", "verified", "2026-01-01", mode="rules")
    for question, name in [("What is Server A's database host?", "Server A"),
                           ("What is Server I's database host?", "Server I")]:
        assert refused(ask(c, question), name)
    c.close()
