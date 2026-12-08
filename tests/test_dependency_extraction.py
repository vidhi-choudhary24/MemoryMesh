"""Fix 1: dependency claims are never accepted from ordinary text extraction (AI or rules).

Dependencies may only be stored as structured claims (the demo_claims pathway). The AI is mocked:
requests.post is replaced by a fake reply, so no request ever leaves this computer and no API key is
used. Every test uses an in-memory database.
"""
import json
from unittest import mock

import pytest

from memorymesh import config, db, dependency_impact
from memorymesh.memory import ingest

GOOD = {"entity": "Server A", "attribute": "python_version", "value": "3.12", "scope": "production",
        "valid_from": None, "claim_type": "statement"}
# What the AI returned in the live test that exposed the problem (note 5 in My memory)
LIVE_TEXT = ("The Inventory Application depends on the Test Database Server's Python version for production "
             "compatibility.")
LIVE_CLAIM = {"entity": "Inventory Application", "attribute": "depends_on",
              "value": "Test Database Server's Python version", "scope": "production",
              "valid_from": None, "claim_type": "statement"}
REFUSAL = "dependencies cannot be added through ordinary text extraction"


@pytest.fixture
def conn():
    c = db.connect(":memory:")
    yield c
    c.close()


def _fake_gemini(payload_text):
    response = mock.Mock(status_code=200)
    response.json.return_value = {"candidates": [{"content": {"parts": [{"text": payload_text}]}}]}
    return response


def run(conn, claims, mode="llm", text=LIVE_TEXT):
    """Ingest `text` while the (fake) AI answers with `claims`. Returns the report and the fake post."""
    with mock.patch.object(config, "GEMINI_API_KEY", "fake-key-for-tests"), \
            mock.patch("memorymesh.llm.requests.post",
                       return_value=_fake_gemini(json.dumps({"claims": claims}))) as post, \
            mock.patch("memorymesh.llm.time.sleep"):
        report = ingest(conn, text, "Me", "normal", "2026-12-05", mode=mode)
    return report, post


def stored(conn):
    return [tuple(r) for r in conn.execute("SELECT e.name, m.attribute, m.value, m.scope FROM memories m "
                                           "JOIN entities e ON e.id = m.entity_id ORDER BY m.id")]


@pytest.mark.parametrize("mode", ["llm", "auto"])
def test_the_live_depends_on_claim_is_skipped_with_a_warning(conn, mode):
    report, post = run(conn, [LIVE_CLAIM], mode=mode)
    assert post.call_count == 1, "only the fake AI was asked"
    assert stored(conn) == [], "nothing was stored"
    assert report.error == f"Nothing was saved: {REFUSAL}; they can only be stored as structured claims."
    assert "Skipped 1 dependency claim(s)" in report.warning and "claim 1: depends_on" in report.warning
    assert "AI unavailable" not in report.warning, "a refused dependency is not treated as an AI failure"


@pytest.mark.parametrize("attribute", ["depends_on", "depends_on_python_version", "depends_on_nodejs_version",
                                       "depends_on_database_host", "depends_on_os_version",
                                       "Depends On Python Version", "depends_on_anything_else"])
@pytest.mark.parametrize("mode", ["llm", "auto"])
def test_every_dependency_attribute_from_ai_is_skipped(conn, mode, attribute):
    claim = {**LIVE_CLAIM, "attribute": attribute, "value": "The Test Database Server"}
    report, _ = run(conn, [claim], mode=mode)
    assert stored(conn) == []
    assert REFUSAL in report.error and REFUSAL in report.warning
    assert dependency_impact.dependency_edges(conn) == ([], [])


@pytest.mark.parametrize("mode", ["llm", "auto"])
def test_an_ordinary_claim_next_to_a_dependency_claim_is_kept(conn, mode):
    dependency = {**LIVE_CLAIM, "attribute": "depends_on_python_version", "value": "The Test Database Server"}
    report, _ = run(conn, [GOOD, dependency], mode=mode, text="Server A uses Python 3.12 in production.")
    assert not report.error and report.method == "llm"
    assert stored(conn) == [("Server A", "python_version", "3.12", "production")]
    assert report.warning == (f"Skipped 1 dependency claim(s): {REFUSAL}; they can only be stored as "
                              "structured claims (claim 2: depends_on_python_version).")


@pytest.mark.parametrize("mode", ["llm", "auto"])
def test_ordinary_ai_claims_are_unchanged(conn, mode):
    report, _ = run(conn, [GOOD], mode=mode, text="Server A uses Python 3.12 in production.")
    assert not report.error and report.warning is None and report.method == "llm"
    assert stored(conn) == [("Server A", "python_version", "3.12", "production")]


def test_rule_based_extraction_is_unchanged_and_stores_no_dependency(conn):
    with mock.patch("memorymesh.llm.requests.post") as post:
        ordinary = ingest(conn, "Server A uses Python 3.12 in production.", "Me", "normal", "2026-12-05",
                          mode="rules")
        live = ingest(conn, LIVE_TEXT, "Me", "normal", "2026-12-05", mode="rules")
    assert post.call_count == 0
    assert not ordinary.error and ordinary.warning is None
    assert ("Server A", "python_version", "3.12", "production") in stored(conn)
    assert not any(attribute.startswith("depends_on") for _, attribute, _, _ in stored(conn))
    assert live.warning is None or REFUSAL not in live.warning      # the rules never produced one to refuse


def test_structured_dependency_claims_still_work(conn):
    with mock.patch("memorymesh.llm.requests.post") as post:
        ingest(conn, "Server Orion uses Python 3.11 in production.", "Ops", "verified", "2026-01-05", mode="rules")
        report = ingest(conn, "App Nimbus relies on Server Orion's Python version.", "Platform", "verified",
                        "2026-01-06", mode="demo",
                        demo_claims=[{"entity": "App Nimbus", "attribute": "depends_on_python_version",
                                      "value": "Server Orion", "scope": None}])
    assert post.call_count == 0
    assert not report.error and report.warning is None
    assert ("App Nimbus", "depends_on_python_version", "Server Orion", "general") in stored(conn)
    edges, ignored = dependency_impact.dependency_edges(conn)
    assert [(e.downstream, e.upstream, e.watched) for e in edges] == [("App Nimbus", "Server Orion",
                                                                       "python_version")] and ignored == []
