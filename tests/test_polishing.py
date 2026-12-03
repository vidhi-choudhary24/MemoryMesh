"""M2 regression tests: the AI may only add one fact-free introduction sentence; the MemoryMesh
answer is never changed. In-memory databases and mocked AI only (no network, no API key).
"""
from unittest import mock

import pytest

from memorymesh import config, db, retrieval
from memorymesh.llm import LLMError
from memorymesh.memory import ingest, open_reviews, resolve_review
from memorymesh.retrieval import ask, polish_with_ai

CURRENT = "What is Server A's database host?"
BOTH = "What does Server A use?"
GOOD_INTRO = "Here is what memory has recorded about this."


@pytest.fixture
def conn():
    c = db.connect(":memory:")
    ingest(c, "Server A's database host is db-01.", "Ops", "verified", "2026-01-01", mode="rules")      # M1
    ingest(c, "Server A uses Python 3.12 in production.", "Ops", "verified", "2026-01-01", mode="rules")  # M2
    ingest(c, "Server A's database host is db-99.", "Forum", "verified", "2026-02-01", mode="rules")      # M3
    resolve_review(c, open_reviews(c)[0]["id"], "keep_existing")                                          # rejected
    yield c
    c.close()


def polish(conn, question, reply=None, error=None):
    """The plain answer, the polished answer and how often the AI was called."""
    original = ask(conn, question)
    with mock.patch.object(retrieval, "call_gemini", return_value=reply, side_effect=error) as ai:
        polished = polish_with_ai(conn, original)
    return original, polished, ai.call_count


def assert_unchanged(original, polished):
    assert polished.text == original.text and polished.polished is False
    assert polished.facts == original.facts


# ---------------- The AI tries to change the answer: never shown ----------------

@pytest.mark.parametrize("question,make_reply", [
    (CURRENT, lambda t: t.replace("db-01", "db-02")),                                     # 1 value
    (CURRENT, lambda t: "Server A uses db-02 [M1]."),
    (CURRENT, lambda t: t.replace("2026-01-01", "2024-07-15")),                           # 2 date
    ("Has Server A ever used database host db-99?", lambda t: "Yes, Server A uses it."),  # 3 No -> Yes
    ("Has Server A ever used database host db-01?", lambda t: "No, that host was never used."),  # Yes -> No
    (CURRENT, lambda t: t.replace(" [M1]", "")),                                          # 4 citation removed
    (CURRENT, lambda t: t + " Also Python [M2]."),                                        # citation added
    (CURRENT, lambda t: "The weather is lovely today."),                                  # unrelated
])
def test_ai_cannot_change_the_answer(conn, question, make_reply):
    original = ask(conn, question)
    _, polished, _ = polish(conn, question, make_reply(original.text))
    assert_unchanged(original, polished)


def test_value_and_date_changes_are_rejected(conn):
    for reply in ["Current memory: Server A uses db-02 [M1]", "Server A uses db-01 since 2024-07-15",
                  "Yes, Server A has used that host.", "No, Server A has not used that host."]:
        original, polished, _ = polish(conn, CURRENT, reply)
        assert_unchanged(original, polished)


def test_swapped_values_between_two_cited_facts_are_rejected(conn):
    original = ask(conn, BOTH)
    assert "**db-01**" in original.text and "**3.12**" in original.text
    swapped = original.text.replace("db-01", "@@").replace("3.12", "db-01").replace("@@", "3.12")
    _, polished, _ = polish(conn, BOTH, swapped)
    assert_unchanged(original, polished)


# ---------------- Uncited answers and AI switched off: the AI is never called ----------------

@pytest.mark.parametrize("question", ["Has Server A ever used database host db-77?",
                                      "When did Server Q change its owner?"])
def test_uncited_answer_is_never_sent_to_the_ai(conn, question):
    original, polished, calls = polish(conn, question, "Yes, Server A has used db-77 since 2025.")
    assert "[M" not in original.text and calls == 0
    assert_unchanged(original, polished)


def test_ai_disabled_does_not_call_the_ai(conn):
    plain = ask(conn, CURRENT)
    with mock.patch.object(retrieval, "call_gemini") as ai:
        answer = ask(conn, CURRENT, use_ai=False)
    assert ai.call_count == 0 and answer.text == plain.text and answer.polished is False


# ---------------- Validation of the introduction ----------------

@pytest.mark.parametrize("reply", [
    "", "   ",                                                       # 7 empty
    "Here is what memory has.\nServer A uses db-01.",                # 9 several lines
    "Here is a summary " + "of everything " * 12,                    # 10 too long
    "Here are the 2 facts memory holds.",                            # 11 digits
    "Here is the fact [M1].", "Here is the fact [M].",               # 12 citations
    "Yes, here is what memory holds.", "No record matches exactly.",  # 13 verdict / negation words
    "Memory has never seen this.", "This is not what you think.", "It isn't recorded like that.",
    "Here is the current host.", "That value was rejected.", "This is true.",
    "Here is everything since spring.", "This was historical.", "Here is the pending review.",
    "Here is what memory held in June.",                             # 14 date without digits
    "Here is what we know about db-primary.",                        # identifier
    "Here is the host at example.com, as recorded.",
    "Here you go. Server A uses it.",                                # second sentence
    "Here is what memory holds: everything.",                        # a list / an answer after a colon
])
def test_invalid_introductions_are_rejected(conn, reply):
    original, polished, _ = polish(conn, CURRENT, reply)
    assert_unchanged(original, polished)


@pytest.mark.parametrize("reply", ["Here is what memory has recorded about this.\r\n",   # trimmed to one line
                                   "Here is what memory holds about Python."])         # names no value
def test_harmless_introductions_are_accepted(conn, reply):
    original, polished, _ = polish(conn, CURRENT, reply)
    assert polished.polished and polished.text == f"{reply.strip()}\n\n{original.text}"


def test_value_from_the_answer_is_rejected_even_without_digits(conn):
    ingest(conn, "Alice is vegetarian.", "Ops", "verified", "2026-01-01", mode="rules")
    for reply in ["Alice is vegetarian, as you know.", "Here is the Vegetarian diet entry."]:
        original, polished, _ = polish(conn, "What is Alice's diet?", reply)
        assert "**vegetarian**" in original.text
        assert_unchanged(original, polished)


def test_banned_words_use_word_boundaries(conn):
    for reply in ["Here is a note about this setup.", "Here is another look at this.",
                  "Here is the knowledge memory holds."]:
        original, polished, _ = polish(conn, CURRENT, reply)
        assert polished.polished and polished.text == f"{reply}\n\n{original.text}"


def test_length_limit_is_one_hundred_sixty_characters(conn):
    exactly = ("Here is a summary of what memory holds" + " for you" * 20)[:159] + "."
    assert len(exactly) == 160
    original, polished, _ = polish(conn, CURRENT, exactly)
    assert polished.polished
    original, polished, _ = polish(conn, CURRENT, exactly[:-1] + "s.")
    assert_unchanged(original, polished)


# ---------------- A valid introduction ----------------

def test_valid_introduction_is_added_above_the_exact_answer(conn):
    original, polished, calls = polish(conn, CURRENT, f"  {GOOD_INTRO}  ")
    assert calls == 1 and polished.polished is True
    assert polished.text == f"{GOOD_INTRO}\n\n{original.text}"
    assert polished.text[len(GOOD_INTRO) + 2:] == original.text      # byte for byte
    assert polished.facts == original.facts and polished.query is original.query
    assert original.polished is False and not original.text.startswith(GOOD_INTRO)   # the input is not mutated


def test_prompt_does_not_contain_the_answer(conn):
    original = ask(conn, CURRENT)
    with mock.patch.object(retrieval, "call_gemini", return_value=GOOD_INTRO) as ai:
        polish_with_ai(conn, original)
    prompt = ai.call_args.args[0]
    assert CURRENT in prompt and "db-01" not in prompt and "[M1]" not in prompt


# ---------------- Errors and malformed replies ----------------

@pytest.mark.parametrize("error", [LLMError("busy"), AttributeError("'NoneType' has no strip"),
                                   TypeError("bad reply")])
def test_ai_errors_return_the_original_answer(conn, error):
    original, polished, calls = polish(conn, CURRENT, error=error)
    assert calls == 1
    assert_unchanged(original, polished)


@pytest.mark.parametrize("reply", [None, 42, ["Here is the answer."], {"intro": GOOD_INTRO}, True])
def test_non_text_reply_returns_the_original_answer(conn, reply):
    original, polished, _ = polish(conn, CURRENT, reply)
    assert_unchanged(original, polished)


def test_unrelated_errors_are_not_swallowed(conn):
    with pytest.raises(RuntimeError):
        polish(conn, CURRENT, error=RuntimeError("a real bug"))


def test_malformed_gemini_reply_does_not_crash_ask(conn):
    """Gemini returns a non-text 'text' field: llm.py fails on .strip(); Ask still answers."""
    response = mock.Mock(status_code=200)
    response.json.return_value = {"candidates": [{"content": {"parts": [{"text": None}]}}]}
    with mock.patch.object(config, "GEMINI_API_KEY", "fake-key"), \
            mock.patch("memorymesh.llm.requests.post", return_value=response):
        answer = ask(conn, CURRENT, use_ai=True)
    assert answer.text == ask(conn, CURRENT).text and answer.polished is False


# ---------------- Cache: every cached reply is validated again ----------------

def _fake_gemini(text):
    response = mock.Mock(status_code=200)
    response.json.return_value = {"candidates": [{"content": {"parts": [{"text": text}]}}]}
    return response


@pytest.mark.parametrize("reply,accepted", [(GOOD_INTRO, True), ("Server A uses db-02 [M1].", False)])
def test_cached_reply_is_validated_every_time(conn, reply, accepted):
    plain = ask(conn, CURRENT)
    with mock.patch.object(config, "GEMINI_API_KEY", "fake-key"), \
            mock.patch("memorymesh.llm.requests.post", return_value=_fake_gemini(reply)) as post, \
            mock.patch.object(retrieval, "_valid_intro", wraps=retrieval._valid_intro) as check:
        first = ask(conn, CURRENT, use_ai=True)
        second = ask(conn, CURRENT, use_ai=True)
    assert post.call_count == 1 and check.call_count == 2            # second reply came from the cache
    cached = conn.execute("SELECT response FROM llm_cache").fetchall()
    assert [r["response"] for r in cached] == [reply]                 # the cache keeps the raw reply
    for answer in (first, second):
        assert answer.polished is accepted
        assert answer.text == (f"{GOOD_INTRO}\n\n{plain.text}" if accepted else plain.text)
