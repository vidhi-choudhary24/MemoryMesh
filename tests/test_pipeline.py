"""End-to-end tests: text -> database -> answers. The AI is mocked, so no API key is needed."""
from unittest import mock

import pytest

from memorymesh import config, db, demo, evaluation, llm
from memorymesh.extractor import finalize_claim
from memorymesh.memory import ingest, open_reviews, resolve_review
from memorymesh.retrieval import ask


@pytest.fixture
def conn():
    return db.connect(":memory:")


def statuses(conn):
    return {r["id"]: r["status"] for r in conn.execute("SELECT id, status FROM memories")}


def test_demo_decisions_and_questions(conn):
    for event, report in demo.replay(conn):
        got = ", ".join(f"{o.decision.decision}/{o.decision.sub_type}" for o in report.outcomes)
        assert got == event["expected"], f"step {event['step']}"
    for question, answer, passed, problems in demo.check_questions(conn):
        assert passed, f"{question}: {problems}\n{answer.text}"


def test_demo_also_works_from_raw_text_with_rules(conn):
    for event, report in demo.replay(conn, use_saved_claims=False, mode="rules"):
        got = ", ".join(f"{o.decision.decision}/{o.decision.sub_type}" for o in report.outcomes)
        assert got == event["expected"], f"step {event['step']}: {event['text']}"


def test_evaluation_cases_all_pass():
    failures = [(r["id"], r["expected"], r["actual"]) for r in evaluation.run_all("rules") if not r["passed"]]
    assert not failures


def test_history_is_kept_after_replace(conn):
    ingest(conn, "Server A uses Python 3.10 in production.", "Ops Wiki", "verified", "2025-01-10", mode="rules")
    ingest(conn, "On 2026-06-01, Server A migrated to Python 3.12 in production.", "SRE", "normal",
           "2026-06-03", mode="rules")
    old = conn.execute("SELECT * FROM memories WHERE value = '3.10'").fetchone()
    assert old["status"] == "historical" and old["valid_to"] == "2026-06-01"
    assert conn.execute("SELECT COUNT(*) FROM memory_history WHERE memory_id = ?", (old["id"],)).fetchone()[0] == 2


def test_api_failure_never_changes_memory(conn):
    ingest(conn, "Server A uses Python 3.10 in production.", "Ops Wiki", "verified", "2025-01-10", mode="rules")
    before = statuses(conn)
    with mock.patch.object(config, "GEMINI_API_KEY", "fake-key"), \
            mock.patch("memorymesh.llm.requests.post", side_effect=llm.requests.ConnectionError()), \
            mock.patch("memorymesh.llm.time.sleep"):
        report = ingest(conn, "Server A migrated to Python 3.12 in production.", mode="llm")
    assert report.error and "unavailable" in report.error
    assert statuses(conn) == before


def test_auto_mode_falls_back_to_rules_with_a_warning(conn):
    with mock.patch.object(config, "GEMINI_API_KEY", ""):
        report = ingest(conn, "Server A uses Python 3.10 in production.", mode="auto")
    assert report.method == "rules" and "AI unavailable" in report.warning
    assert report.outcomes[0].decision.decision == "COEXIST"


def _fake_gemini(payload_text):
    response = mock.Mock(status_code=200)
    response.json.return_value = {"candidates": [{"content": {"parts": [{"text": payload_text}]}}]}
    return response


def test_llm_json_is_parsed_and_cached(conn):
    payload = ('{"claims": [{"entity": "Server A", "attribute": "Python Version", "value": "Python 3.12", '
               '"scope": "prod", "valid_from": null, "claim_type": "statement"}]}')
    with mock.patch.object(config, "GEMINI_API_KEY", "fake-key"), \
            mock.patch("memorymesh.llm.requests.post", return_value=_fake_gemini(payload)) as post:
        ingest(conn, "Server A is on Python 3.12 in prod.", mode="llm")
        ingest(conn, "Server A is on Python 3.12 in prod.", mode="llm")
    assert post.call_count == 1   # second call answered from the cache
    row = conn.execute("SELECT * FROM memories ORDER BY id LIMIT 1").fetchone()
    assert (row["attribute"], row["scope"]) == ("python_version", "production")


def test_invalid_llm_json_is_reported_without_a_retry(conn):
    with mock.patch.object(config, "GEMINI_API_KEY", "fake-key"), \
            mock.patch("memorymesh.llm.requests.post", return_value=_fake_gemini("not json")) as post, \
            mock.patch("memorymesh.llm.time.sleep") as sleep:
        report = ingest(conn, "Server A uses Python 3.12.", mode="llm")
    assert report.error and "valid JSON" in report.error
    assert post.call_count == 1 and sleep.call_count == 0        # same prompt at temperature 0: no retry
    assert conn.execute("SELECT COUNT(*) FROM memories").fetchone()[0] == 0


def test_ai_cannot_invent_an_update():
    """The AI says 'update' but the text has no change word: treated as a plain statement."""
    c = finalize_claim({"entity": "Server A", "attribute": "python_version", "value": "3.12",
                        "scope": "production", "claim_type": "update"},
                       "Server A uses Python 3.12 in production.", "2026-06-10")
    assert c.claim_type == "statement"


def test_ai_cannot_invent_a_date():
    c = finalize_claim({"entity": "Server A", "attribute": "python_version", "value": "3.12",
                        "valid_from": "2020-01-01"}, "Server A uses Python 3.12.", "2026-06-10")
    assert c.valid_from == "2026-06-10" and c.valid_from_approx


def test_human_review_keep_existing(conn):
    ingest(conn, "Server A's database host is db-01.", "Ops Wiki", "verified", "2026-06-12", mode="rules")
    ingest(conn, "Server A's database host is db-02.", "Net Wiki", "normal", "2026-06-13", mode="rules")
    pending = open_reviews(conn)
    assert len(pending) == 1
    decision = resolve_review(conn, pending[0]["id"], "keep_existing", "db-02 was a typo")
    assert decision.decision == "REJECT"
    assert "db-01" in ask(conn, "What is Server A's database host?").text
    assert not open_reviews(conn)


def test_unknown_question_does_not_invent(conn):
    ingest(conn, "Server A uses Python 3.10 in production.", mode="rules")
    assert "won't guess" in ask(conn, "What Python version does Server A use in staging?").text
