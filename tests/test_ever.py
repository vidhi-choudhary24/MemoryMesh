"""M1 regression tests: "Has X ever used <value>?" must be about the value asked, never a Yes
for whatever happens to be stored. All tests use in-memory databases.
"""
import pytest

from memorymesh import db
from memorymesh.memory import ingest, open_reviews, resolve_review
from memorymesh.retrieval import ask, understand_question


@pytest.fixture
def conn():
    c = db.connect(":memory:")
    yield c
    c.close()


def add(conn, text, observed="2026-01-01", trust="verified"):
    report = ingest(conn, text, "Ops Wiki", trust, observed, mode="rules")
    assert not report.error, report.error
    return ", ".join(f"{o.decision.decision}/{o.decision.sub_type}" for o in report.outcomes)


def values(answer):
    return [r["value"] for r in answer.facts]


@pytest.fixture
def db01(conn):
    add(conn, "Server A's database host is db-01.")
    return conn


@pytest.fixture
def replaced(conn):
    """db-01, then db-02 (db-01 becomes historical)."""
    add(conn, "Server A's database host is db-01.")
    assert add(conn, "Server A's database host is now db-02.", "2026-02-01") == "REPLACE/supersede"
    return conn


# ---------------- The value asked about ----------------

def test_value_never_recorded_is_no(db01):
    a = ask(db01, "Has Server A ever used database host db-99?")
    assert a.query.value == "db-99"
    assert a.text.startswith("No.") and "db-01" not in a.text and a.facts == []


def test_stored_value_is_yes(db01):
    a = ask(db01, "Has Server A ever used database host db-01?")
    assert a.text.startswith("Yes") and values(a) == ["db-01"]


def test_previously_used_value_is_yes_and_only_that_value(replaced):
    a = ask(replaced, "Has Server A ever used database host db-01?")
    assert a.text.startswith("Yes") and values(a) == ["db-01"]
    assert a.facts[0]["status"] == "historical" and "db-02" not in a.text


def test_other_value_never_recorded_is_no(replaced):
    a = ask(replaced, "Has Server A ever used database host db-77?")
    assert a.text == "No. Nothing like that has ever been recorded."


def test_rejected_claim_is_not_accepted_history(db01):
    add(db01, "Server A's database host is db-99.", "2026-02-01")
    resolve_review(db01, open_reviews(db01)[0]["id"], "keep_existing")
    a = ask(db01, "Has Server A ever used database host db-99?")
    assert a.text.startswith("No. Memory has never accepted this.")
    assert "db-99 from Ops Wiki was rejected" in a.text and "Yes" not in a.text


def test_pending_claim_is_explained_as_waiting_for_review(db01):
    assert add(db01, "Server A's database host is db-99.", "2026-02-01") == "REVIEW/conflict"
    a = ask(db01, "Has Server A ever used database host db-99?")
    assert a.text.startswith("No. Memory has never accepted this.")
    assert "db-99 from Ops Wiki is waiting for review (not counted as true)" in a.text


def test_question_without_an_attribute(replaced):
    add(replaced, "Server A uses Python 3.12.4 in production.")
    a = ask(replaced, "Has Server A ever used db-02?")
    assert a.query.attribute is None and a.query.value == "db-02"
    assert a.text.startswith("Yes") and values(a) == ["db-02"]                # not db-01, not Python


def test_case_insensitive_match(db01):
    a = ask(db01, "Has Server A ever used database host DB-01?")
    assert a.text.startswith("Yes") and values(a) == ["db-01"]


@pytest.mark.parametrize("host", ["10.0.0.5", "db01.prod.example.com"])
def test_ip_address_and_dotted_hostname(conn, host):
    add(conn, f"Server A's database host is {host}.")
    a = ask(conn, f"Has Server A ever used database host {host}?")
    assert (a.query.value, a.query.scope) == (host, None)                       # 'prod' in a host is no environment
    assert a.text.startswith("Yes") and values(a) == [host]
    assert ask(conn, "Has Server A ever used database host 10.0.0.6?").text.startswith("No.")


def test_dates_and_entity_digits_are_not_values(conn):
    add(conn, "Server 2's database host is db-01.")
    q = understand_question(conn, "Has Server 2 ever used database host db-99 since 1 June 2026 or 2026-05-01?")
    assert (q.entity, q.value_candidates, q.value) == ("Server 2", ["db-99"], "db-99")
    assert ask(conn, "Has Server 2 ever used database host db-99?").text.startswith("No.")


# ---------------- No single value: a neutral answer, never Yes ----------------

def test_no_value_asked_lists_recorded_values_without_yes(db01):
    a = ask(db01, "Has Server A ever used a database host?")
    assert a.text.startswith("I could not tell which value you are asking about. Recorded values:")
    assert "Yes" not in a.text and values(a) == ["db-01"]


def test_several_values_asked_is_ambiguous(replaced):
    a = ask(replaced, "Has Server A ever used db-01 or db-03?")
    assert a.query.value is None and a.query.value_candidates == ["db-01", "db-03"]
    assert a.text.startswith("I could not tell which single value you are asking about (db-01, db-03).")
    assert "Yes" not in a.text and not a.text.startswith("No")


def test_value_without_digits_is_not_guessed(conn):
    add(conn, "Alice is vegetarian.")
    a = ask(conn, "Has Alice ever been vegan?")
    assert a.query.value is None
    assert a.text.startswith("I could not tell which value") and "Yes" not in a.text


def test_neutral_answer_lists_only_accepted_values(db01):
    add(db01, "Server A's database host is db-99.", "2026-02-01")                 # pending review
    a = ask(db01, "Has Server A ever used a database host?")
    assert values(a) == ["db-01"]


# ---------------- Python versions (unchanged) ----------------

def test_python_versions(conn):
    add(conn, "Server A uses Python 3.12.4 in production.")
    assert ask(conn, "Has Server A ever used Python 3.12.4?").text.startswith("Yes")
    assert ask(conn, "Has Server A ever used Python 3.12?").text.startswith("No.")   # no approximate match
    report = ingest(conn, "Server A uses Python 2.7 in production.", "Forum", "unverified", "2026-02-01", mode="rules")
    assert report.outcomes[0].decision.decision == "REJECT"
    a = ask(conn, "Did Server A ever use Python 2.7?")                                # the demo question
    assert a.text.startswith("No") and "rejected" in a.text and "Yes" not in a.text


def test_previously_questions_are_unchanged(db01):
    """'previously' is not an 'ever' question (not changed by M1)."""
    assert ask(db01, "Did Server A previously use db-99?").query.intent == "current"
