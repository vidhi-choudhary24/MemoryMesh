"""M3 regression tests: malformed AI extraction output never crashes, never writes garbage to
memory, and always leaves the observation marked. The AI is mocked (no network, no API key);
every test uses an in-memory database.
"""
import json
from unittest import mock

import pytest

from memorymesh import config, db, llm
from memorymesh import memory as memory_module
from memorymesh.memory import ingest

TEXT = "Server A uses Python 3.12 in production."
GOOD = {"entity": "Server A", "attribute": "python_version", "value": "3.12", "scope": "production",
        "valid_from": None, "claim_type": "statement"}
MEMORY_TABLES = ("memories", "decisions", "memory_history", "evidence")


@pytest.fixture
def conn():
    c = db.connect(":memory:")
    yield c
    c.close()


def _fake_gemini(payload_text):
    response = mock.Mock(status_code=200)
    response.json.return_value = {"candidates": [{"content": {"parts": [{"text": payload_text}]}}]}
    return response


def run(conn, answer, mode="llm", text=TEXT):
    """Ingest TEXT while the AI answers with `answer` (a JSON-able object, or raw text)."""
    payload = answer if isinstance(answer, str) else json.dumps(answer)
    with mock.patch.object(config, "GEMINI_API_KEY", "fake-key"), \
            mock.patch("memorymesh.llm.requests.post", return_value=_fake_gemini(payload)) as post, \
            mock.patch("memorymesh.llm.time.sleep"):
        report = ingest(conn, text, "Ops", "verified", "2026-01-01", mode=mode)
    return report, post


def counts(conn):
    return {t: conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for t in MEMORY_TABLES}


def observation(conn, report):
    return conn.execute("SELECT extraction_method, extraction_error FROM observations WHERE id = ?",
                        (report.observation_id,)).fetchone()


def stored(conn):
    return [tuple(r) for r in conn.execute("SELECT e.name, m.attribute, m.value, m.scope FROM memories m "
                                           "JOIN entities e ON e.id = m.entity_id ORDER BY m.id")]


BAD_FIELDS = [
    ("scope", ["prod"]), ("scope", 5), ("scope", {"env": "prod"}), ("scope", True),
    ("entity", ["Server A"]), ("entity", {"name": "Server A"}),
    ("value", ["3.12"]), ("value", {"v": "3.12"}), ("value", 3.12), ("value", False),
    ("attribute", 7), ("attribute", ["python_version"]), ("attribute", {"a": "python_version"}),
]


# ---------------- One malformed field: llm mode fails safely ----------------

@pytest.mark.parametrize("field,bad", BAD_FIELDS)
def test_malformed_field_in_llm_mode_fails_safely(conn, field, bad):
    report, _ = run(conn, {"claims": [{**GOOD, field: bad}]}, mode="llm")
    assert report.method == "failed" and not report.outcomes
    assert "only malformed claims" in report.error and f"'{field}' is a {type(bad).__name__}" in report.error
    assert counts(conn) == {t: 0 for t in MEMORY_TABLES}
    assert tuple(observation(conn, report)) == ("failed", report.error)


@pytest.mark.parametrize("field,bad", BAD_FIELDS)
def test_malformed_field_in_auto_mode_falls_back_to_rules(conn, field, bad):
    report, _ = run(conn, {"claims": [{**GOOD, field: bad}]}, mode="auto")
    assert report.method == "rules" and not report.error
    assert "AI unavailable, used simple rules instead" in report.warning and "malformed" in report.warning
    assert stored(conn) == [("Server A", "python_version", "3.12", "production")]   # nothing like "['3.12']"
    assert tuple(observation(conn, report)) == ("rules", None)


# ---------------- Mixed and all-malformed answers ----------------

@pytest.mark.parametrize("mode", ["llm", "auto"])
def test_valid_claim_is_kept_and_malformed_one_skipped(conn, mode):
    bad = {**GOOD, "value": "3.13", "scope": ["staging"]}
    report, _ = run(conn, {"claims": [GOOD, bad]}, mode=mode)
    assert report.method == "llm" and not report.error
    assert report.warning == "Skipped 1 malformed claim(s): claim 2: 'scope' is a list, not text."
    assert stored(conn) == [("Server A", "python_version", "3.12", "production")]
    assert observation(conn, report)["extraction_method"] == "llm"


def test_all_claims_malformed(conn):
    answer = {"claims": [{**GOOD, "scope": ["prod"]}, {**GOOD, "value": {"v": "3.13"}}, "Server A uses 3.12"]}
    report, _ = run(conn, answer, mode="llm")
    assert report.method == "failed" and counts(conn) == {t: 0 for t in MEMORY_TABLES}
    for part in ("claim 1: 'scope' is a list", "claim 2: 'value' is a dict", "claim 3 is a str, not an object"):
        assert part in report.error
    report, _ = run(conn, answer, mode="auto")
    assert report.method == "rules" and stored(conn) == [("Server A", "python_version", "3.12", "production")]


# ---------------- Missing, null and loosely-typed optional fields (unchanged behaviour) ----------------

def test_missing_and_null_fields_keep_existing_behaviour(conn):
    report, _ = run(conn, {"claims": [{**GOOD, "entity": None}]})
    assert report.outcomes[0].claim.entity == "it" and report.outcomes[0].decision.sub_type == "entity_unclear"
    report, _ = run(conn, {"claims": [{k: v for k, v in GOOD.items() if k != "attribute"}]},
                    text="Server B uses Python 3.12.")
    assert report.outcomes[0].claim.attribute == "unknown"                          # kept for compatibility
    report, _ = run(conn, {"claims": [{**GOOD, "scope": "null"}]}, text="Server C uses Python 3.12.")
    assert report.outcomes[0].claim.scope == "general" and not report.warning
    report, _ = run(conn, {"claims": [{**GOOD, "value": None}]}, text="Server D uses Python 3.12.")
    assert report.error.startswith("No facts were found") and not report.warning


@pytest.mark.parametrize("field,bad", [("valid_from", ["2026-01-01"]), ("valid_from", 20260101),
                                       ("claim_type", ["update"]), ("claim_type", {"t": "event"})])
def test_non_text_valid_from_and_claim_type_count_as_absent(conn, field, bad):
    report, _ = run(conn, {"claims": [{**GOOD, field: bad}]})
    claim = report.outcomes[0].claim
    assert not report.error and not report.warning
    assert (claim.claim_type, claim.valid_from, claim.valid_from_approx) == ("statement", "2026-01-01", True)


# ---------------- Cache, outer structure, non-JSON ----------------

def test_malformed_cached_answer_submitted_again(conn):
    answer = {"claims": [{**GOOD, "scope": ["prod"]}]}
    first, post = run(conn, answer)
    assert conn.execute("SELECT COUNT(*) FROM llm_cache").fetchone()[0] == 1       # cache is left as it is
    with mock.patch.object(config, "GEMINI_API_KEY", "fake-key"), \
            mock.patch("memorymesh.llm.requests.post") as again:
        second = ingest(conn, TEXT, "Ops", "verified", "2026-01-01", mode="llm")
    assert again.call_count == 0                                                     # answered from the cache
    assert second.method == "failed" and second.error == first.error
    assert counts(conn) == {t: 0 for t in MEMORY_TABLES}


@pytest.mark.parametrize("answer", ["Sure! Server A uses Python 3.12.", {"claims": "Server A uses 3.12"},
                                    {"facts": [GOOD]}, 42])
def test_non_json_and_unexpected_outer_structure(conn, answer):
    report, _ = run(conn, answer, mode="llm")
    assert report.method == "failed" and report.error
    assert tuple(observation(conn, report)) == ("failed", report.error)
    assert counts(conn) == {t: 0 for t in MEMORY_TABLES}
    report, _ = run(conn, answer, mode="auto")
    assert report.method == "rules" and "AI unavailable" in report.warning


# ---------------- Unexpected exception inside extraction ----------------

def test_unexpected_extraction_exception_marks_observation_failed(conn, caplog):
    with mock.patch.object(memory_module, "extract", side_effect=RuntimeError("boom")):
        report = ingest(conn, TEXT, "Ops", "verified", "2026-01-01", mode="rules")
    assert report.method == "failed" and not report.outcomes
    assert report.error == "Extraction failed unexpectedly (RuntimeError: boom)."
    assert tuple(observation(conn, report)) == ("failed", report.error)
    assert counts(conn) == {t: 0 for t in MEMORY_TABLES}
    assert "Traceback" in caplog.text or any(r.exc_info for r in caplog.records)    # logged, not swallowed


# ---------------- Valid output unchanged ----------------

def test_valid_ai_output_is_unchanged(conn):
    report, _ = run(conn, {"claims": [GOOD]})
    assert report.method == "llm" and not report.warning and not report.error
    assert [f"{o.decision.decision}/{o.decision.sub_type}" for o in report.outcomes] == ["COEXIST/new_fact"]
    assert stored(conn) == [("Server A", "python_version", "3.12", "production")]
    assert tuple(observation(conn, report)) == ("llm", None)


def test_rule_based_mode_is_unchanged(conn):
    report = ingest(conn, "Server A's database host changed from db-01 to db-03.", "Ops", "verified",
                    "2026-01-01", mode="rules")
    assert report.method == "rules" and not report.warning
    assert report.outcomes[0].claim.value == "db-03" and report.outcomes[0].claim.previous_value == "db-01"


# ---------------- Each source is called once; every claim goes through _finalize_all once ----------------

from memorymesh import extractor  # noqa: E402


def calls(conn, mode, answer=None, demo_claims=None):
    """Ingest once and count calls to the AI (HTTP and extract_with_llm), the rules, _finalize_all and
    finalize_claim."""
    payload = json.dumps(answer if answer is not None else {"claims": [GOOD]})
    with mock.patch.object(config, "GEMINI_API_KEY", "fake-key"), \
            mock.patch("memorymesh.llm.requests.post", return_value=_fake_gemini(payload)) as post, \
            mock.patch("memorymesh.llm.time.sleep"), \
            mock.patch.object(extractor, "extract_with_llm", wraps=extractor.extract_with_llm) as ai, \
            mock.patch.object(extractor, "extract_with_rules", wraps=extractor.extract_with_rules) as rules, \
            mock.patch.object(extractor, "_finalize_all", wraps=extractor._finalize_all) as final_all, \
            mock.patch.object(extractor, "finalize_claim", wraps=extractor.finalize_claim) as final_one:
        report = ingest(conn, TEXT, "Ops", "verified", "2026-01-01", mode=mode, demo_claims=demo_claims)
    return report, {"http": post.call_count, "ai": ai.call_count, "rules": rules.call_count,
                    "finalize_all": final_all.call_count, "finalize_claim": final_one.call_count}


@pytest.mark.parametrize("mode,answer,expected", [
    ("llm", {"claims": [GOOD]}, dict(http=1, ai=1, rules=0, finalize_all=1, finalize_claim=1)),
    ("auto", {"claims": [GOOD]}, dict(http=1, ai=1, rules=0, finalize_all=1, finalize_claim=1)),
    ("llm", {"claims": [GOOD, {**GOOD, "scope": ["x"]}]}, dict(http=1, ai=1, rules=0, finalize_all=1,
                                                               finalize_claim=2)),
    ("llm", {"claims": [{**GOOD, "scope": ["x"]}]}, dict(http=1, ai=1, rules=0, finalize_all=1, finalize_claim=1)),
    # all malformed in auto mode: the AI once, then the rules once (the approved fallback)
    ("auto", {"claims": [{**GOOD, "scope": ["x"]}]}, dict(http=1, ai=1, rules=1, finalize_all=2, finalize_claim=2)),
    ("rules", None, dict(http=0, ai=0, rules=1, finalize_all=1, finalize_claim=1)),
])
def test_each_extraction_source_is_called_exactly_once(conn, mode, answer, expected):
    _, counted = calls(conn, mode, answer)
    assert counted == expected


def test_demo_claims_are_finalized_once_and_no_source_is_called(conn):
    _, counted = calls(conn, "llm", demo_claims=[GOOD])
    assert counted == dict(http=0, ai=0, rules=0, finalize_all=1, finalize_claim=1)


@pytest.mark.parametrize("mode", ["llm", "auto"])
def test_malformed_claims_cannot_bypass_finalize_all(conn, mode):
    """A malformed claim next to a valid one: finalize_claim raises for it inside _finalize_all, which
    skips it; nothing calls finalize_claim outside _finalize_all, so ingest never crashes."""
    with mock.patch.object(extractor, "finalize_claim", wraps=extractor.finalize_claim) as final_one:
        report, _ = run(conn, {"claims": [GOOD, {**GOOD, "value": "3.13", "scope": ["staging"]}]}, mode=mode)
    raised = [c for c in final_one.call_args_list if c.args[0].get("scope") == ["staging"]]
    assert final_one.call_count == 2 and len(raised) == 1          # one call per claim, no second pass
    assert report.method == "llm" and "claim 2: 'scope' is a list" in report.warning
    assert stored(conn) == [("Server A", "python_version", "3.12", "production")]


def test_malformed_demo_claims_are_skipped_not_crashing(conn):
    report, _ = calls(conn, "rules", demo_claims=[GOOD, {**GOOD, "value": "3.13", "scope": ["staging"]}])
    assert report.method == "demo" and "claim 2: 'scope' is a list" in report.warning
    assert stored(conn) == [("Server A", "python_version", "3.12", "production")]
