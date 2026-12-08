"""Every PreviewResult field that commit() reads is fingerprinted: mode, method, status, state_token and the
AI replies to reuse (_ai_cache_rows), in addition to the text, source, trust, time received, structured
claims and signal text. A result changed after its preview is refused before anything is written,
including the AI cache, and never leads to an AI request.

The AI is faked: requests.post returns a canned Gemini reply and a fake key is set, so an AI request made
at commit would be counted here, never sent. Every test uses an in-memory database.
"""
import json
from unittest import mock

import pytest

from memorymesh import config, db, dependency_form as df
from memorymesh import preview as pv
from memorymesh.memory import ingest

TEXT = "Server A uses Python 3.12 in production."
AT = "2026-12-05T00:02:00"
CLAIM = {"entity": "Server A", "attribute": "python_version", "value": "3.12", "scope": "production",
         "valid_from": None, "claim_type": "statement"}


def _reply(claims):
    response = mock.Mock(status_code=200)
    response.json.return_value = {"candidates": [{"content": {"parts": [{"text": json.dumps({"claims": claims})}]}}]}
    return response


@pytest.fixture
def ai():
    """A fake, configured AI. `ai.call_count` counts every AI request (none ever leaves this computer)."""
    with mock.patch.object(config, "GEMINI_API_KEY", "fake-key-for-tests"), \
            mock.patch("memorymesh.llm.requests.post", return_value=_reply([CLAIM])) as post, \
            mock.patch("memorymesh.llm.time.sleep"):
        yield post


@pytest.fixture
def conn():
    c = db.connect(":memory:")
    yield c
    c.close()


def snapshot(conn):
    """Every table, the AI cache included."""
    return list(conn.iterdump())


def cache(conn):
    return [tuple(r) for r in conn.execute("SELECT key, response FROM llm_cache ORDER BY key")]


def ai_preview(conn, ai, mode="auto"):
    result = pv.preview(conn, TEXT, "Me", "normal", AT, mode=mode)
    assert result.status == "ok" and result.method == "llm" and len(result._ai_cache_rows) == 1
    assert ai.call_count == 1 and cache(conn) == [], "the preview asked the (fake) AI once and wrote nothing"
    return result


def refused(conn, result, ai=None):
    before, calls = snapshot(conn), (ai.call_count if ai else None)
    with pytest.raises(ValueError, match="changed after the preview"):
        pv.commit(conn, result)
    assert snapshot(conn) == before, "a refused commit writes nothing, the AI cache included"
    if ai is not None:
        assert ai.call_count == calls, "a refused commit never asks the AI"


# ---------------- An AI-read note: mode, method and the AI replies ----------------

@pytest.mark.parametrize("mode", ["rules", "llm", "auto", None])
def test_changing_the_mode_is_refused(conn, ai, mode):
    result = ai_preview(conn, ai, mode="auto" if mode != "auto" else "llm")
    result.mode = mode
    refused(conn, result, ai)
    assert cache(conn) == []


def test_changing_the_method_of_an_ai_preview_is_refused(conn, ai):
    result = ai_preview(conn, ai)
    result.method = "rules"
    refused(conn, result, ai)


def test_changing_the_method_of_a_rules_preview_is_refused_and_asks_no_ai(conn, ai):
    """'rules' -> 'llm' with mode 'auto' would otherwise send an AI request nobody previewed."""
    result = pv.preview(conn, TEXT, "Me", "normal", AT, mode="rules")
    assert result.method == "rules" and ai.call_count == 0
    result.mode, result.method = "auto", "llm"
    refused(conn, result, ai)
    assert ai.call_count == 0


@pytest.mark.parametrize("change", ["replaced reply", "emptied", "extra row", "different key"])
def test_changing_the_ai_replies_is_refused_and_writes_no_cache_entry(conn, ai, change):
    result = ai_preview(conn, ai)
    key, response, created = result._ai_cache_rows[0]
    other = json.dumps({"claims": [{**CLAIM, "value": "3.99"}]})
    result._ai_cache_rows = {"replaced reply": [(key, other, created)],
                             "emptied": [],
                             "extra row": [(key, response, created), ("another-key", other, created)],
                             "different key": [("another-key", response, created)]}[change]
    refused(conn, result, ai)
    assert cache(conn) == [], "nothing unpreviewed reached the AI cache"
    assert ai.call_count == 1, "no AI request beyond the preview's own"


def test_an_untouched_ai_preview_saves_its_own_reply_without_asking_again(conn, ai):
    result = ai_preview(conn, ai)
    report = pv.commit(conn, result)
    assert report.method == "llm" and not report.error and ai.call_count == 1
    assert cache(conn) == [(row[0], row[1]) for row in result._ai_cache_rows]
    stored = conn.execute("SELECT value, scope FROM memories").fetchall()
    assert [tuple(r) for r in stored] == [("3.12", "production")]
    with pytest.raises(pv.StalePreview):
        pv.commit(conn, result)                                  # saving the same preview twice
    assert ai.call_count == 1


# ---------------- status and state_token ----------------

def test_turning_a_failed_preview_into_ok_is_refused(conn, ai):
    result = pv.preview(conn, "Nothing useful here.", "Me", "normal", AT, mode="rules")
    assert result.status == "failed"
    result.status = "ok"
    refused(conn, result, ai)
    assert conn.execute("SELECT COUNT(*) FROM observations").fetchone()[0] == 0


def test_turning_an_ok_preview_into_failed_is_refused(conn, ai):
    result = pv.preview(conn, TEXT, "Me", "normal", AT, mode="rules")
    result.status = "failed"
    refused(conn, result, ai)


def test_refreshing_the_state_token_cannot_bypass_the_stale_check(conn, ai):
    result = pv.preview(conn, TEXT, "Me", "normal", AT, mode="rules")
    ingest(conn, "Server B uses Python 3.11 in production.", "Me", "normal", AT, mode="rules")
    result.state_token = pv.state_token(conn)                     # would otherwise look up to date
    refused(conn, result, ai)


def test_an_unchanged_stale_preview_is_still_refused_as_stale(conn, ai):
    result = pv.preview(conn, TEXT, "Me", "normal", AT, mode="rules")
    ingest(conn, "Server B uses Python 3.11 in production.", "Me", "normal", AT, mode="rules")
    before = snapshot(conn)
    with pytest.raises(pv.StalePreview):
        pv.commit(conn, result)
    assert snapshot(conn) == before


def test_a_result_without_a_fingerprint_is_refused(conn, ai):
    result = pv.preview(conn, TEXT, "Me", "normal", AT, mode="rules")
    result._input_digest = None
    refused(conn, result, ai)


# ---------------- Structured previews: the new fields are protected there too ----------------

@pytest.mark.parametrize("field, value", [("mode", "llm"), ("method", "llm"), ("status", "failed"),
                                          ("_ai_cache_rows", [("k", "{}", AT)])])
def test_a_structured_preview_with_a_changed_field_is_refused(conn, ai, field, value):
    ingest(conn, "Server Orion python", "Ops", "verified", "2026-12-05T00:01:00", mode="demo",
           demo_claims=[{"entity": "Server Orion", "attribute": "python_version", "value": "3.11"}])
    check = df.check(conn, "App Nimbus", "Server Orion", "depends_on_python_version", "general")
    result = pv.preview(conn, check.text, "Me", "normal", AT, claims=[check.claim], signal_text=check.signal_text)
    assert result.method == "structured"
    setattr(result, field, value)
    refused(conn, result, ai)
    assert ai.call_count == 0


def test_an_untouched_structured_preview_still_saves(conn, ai):
    ingest(conn, "Server Orion python", "Ops", "verified", "2026-12-05T00:01:00", mode="demo",
           demo_claims=[{"entity": "Server Orion", "attribute": "python_version", "value": "3.11"}])
    check = df.check(conn, "App Nimbus", "Server Orion", "depends_on_python_version", "general")
    result = pv.preview(conn, check.text, "Me", "normal", AT, claims=[check.claim], signal_text=check.signal_text)
    report = pv.commit(conn, result)
    assert report.method == "structured" and ai.call_count == 0 and cache(conn) == []


# ---------------- Display-only fields are not part of the fingerprint ----------------

def test_display_only_fields_do_not_block_a_save(conn, ai):
    result = pv.preview(conn, TEXT, "Me", "normal", AT, mode="rules")
    result.decisions, result.new_memories, result.changed_memories = [], [], []
    result.warning, result.error = "shown only", None
    report = pv.commit(conn, result)
    assert report.method == "rules" and conn.execute("SELECT COUNT(*) FROM memories").fetchone()[0] == 1
    assert ai.call_count == 0


def test_every_field_commit_reads_is_fingerprinted():
    assert set(pv.COMMIT_FIELDS) == {"text", "source_name", "trust_level", "observed_at", "mode", "method",
                                     "status", "state_token", "_ai_cache_rows", "claims", "signal_text"}
