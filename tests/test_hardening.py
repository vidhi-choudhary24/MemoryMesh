"""Hardening before submission: note length limit, failed saves never shown as saved, the Gemini
retry policy, and stored notes shown as plain text.

Temporary or in-memory databases only; every AI call is mocked (no network, no API key).
The plain-text expectations match what was checked in a browser against Streamlit 1.68.
"""
import datetime
import sqlite3
from unittest import mock

import pytest
import requests
import streamlit as st
from streamlit.testing.v1 import AppTest

from memorymesh import config, db, llm
from memorymesh.memory import MAX_NOTE_CHARS, IngestReport, ingest, note_length_error, open_reviews
from memorymesh.preview import preview
from ui.components import plain

TABLES = ("sources", "observations", "entities", "memories", "evidence", "decisions", "memory_history")


def counts(conn) -> dict:
    return {t: conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for t in TABLES}


@pytest.fixture
def conn():
    c = db.connect(":memory:")
    ingest(c, "Server A uses Python 3.10 in production.", "Ops", "verified", "2026-01-01", mode="rules")
    yield c
    c.close()


# ---------------- 1. Note length limit ----------------

def test_the_limit_is_2000_characters():
    assert MAX_NOTE_CHARS == 2000


def test_a_note_at_the_limit_is_accepted(conn):
    note = "Server B uses Python 3.12 in production. " + "x" * (MAX_NOTE_CHARS - 41)
    assert len(note) == MAX_NOTE_CHARS and note_length_error(note) is None
    report = ingest(conn, note, "Ops", "normal", "2026-02-01", mode="rules")
    assert report.error is None and [o.claim.value for o in report.outcomes] == ["3.12"]


def test_spaces_around_a_note_do_not_count():
    assert note_length_error("   " + "x" * MAX_NOTE_CHARS + "\n\n  ") is None


def test_a_longer_note_is_refused_before_anything_is_stored(conn):
    before = counts(conn)
    report = ingest(conn, "x" * (MAX_NOTE_CHARS + 1), "Someone new", "normal", "2026-02-01", mode="rules")
    assert report.observation_id is None and report.outcomes == []
    assert report.error == "This note is 2,001 characters long; the limit is 2,000. Split it into shorter notes."
    assert counts(conn) == before                        # no observation, no new source


def test_a_longer_note_is_never_sent_to_the_ai(conn, monkeypatch):
    monkeypatch.setattr(config, "GEMINI_API_KEY", "fake-key")
    with mock.patch("memorymesh.llm.requests.post") as post:
        report = ingest(conn, "Server B uses Python 3.12. " + "x" * MAX_NOTE_CHARS, "Ops", "normal", "2026-02-01",
                        mode="auto")
    assert post.call_count == 0 and "limit is 2,000" in report.error


def test_the_preview_refuses_a_longer_note(conn):
    before = counts(conn)
    result = preview(conn, "y" * 5000, "Ops", "normal", "2026-02-01", mode="rules")
    assert result.status == "failed" and "This note is 5,000 characters long" in result.error
    assert counts(conn) == before


# ---------------- App tests: temporary database files ----------------

@pytest.fixture
def app(tmp_path, monkeypatch):
    real, sandbox = tmp_path / "real.db", tmp_path / "demo.db"
    monkeypatch.setattr(config, "DB_PATH", real)
    monkeypatch.setattr(config, "DEMO_DB_PATH", sandbox)
    monkeypatch.setattr(config, "EXTRACTION_MODE", "rules")
    monkeypatch.setattr(config, "GEMINI_API_KEY", "")
    for path in (real, sandbox):
        c = db.connect(path)
        ingest(c, "Server A uses Python 3.10 in production.", "Ops", "verified", "2026-01-01", mode="rules")
        c.close()
    st.cache_resource.clear()
    yield real
    st.cache_resource.clear()


def rows(path) -> dict:
    st.cache_resource.clear()                       # release the app's cached connection first
    c = sqlite3.connect(str(path))
    try:
        return {t: c.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for t in TABLES}
    finally:
        c.close()


def start(page: str) -> AppTest:
    at = AppTest.from_file(str(config.ROOT / "app.py"), default_timeout=60).run()
    at.switch_page(f"app_pages/{page}.py").run()
    assert not at.exception
    return at


def preview_on_capture(text="Server A migrated to Python 3.12 in production on 2026-06-01.") -> AppTest:
    at = start("capture")
    at.text_area[0].set_value(text)
    at.date_input[0].set_value(datetime.date(2026, 7, 1))
    at.get("form_submit_button")[0].click().run()
    assert not at.exception
    return at


def shown(at) -> str:
    return " ".join([m.value for m in at.markdown] + [c.value for c in at.caption] + [e.value for e in at.error]
                    + [s.value for s in at.success] + [w.value for w in at.warning] + [i.value for i in at.info])


def test_the_note_box_has_the_limit_and_explains_it(app):
    box = start("capture").text_area[0]
    assert box.max_chars == MAX_NOTE_CHARS and "2,000 characters" in box.help


def test_the_note_box_cuts_longer_text_at_the_limit(app):
    # The box itself stops at 2,000 characters; a longer note that reaches ingest() some other way is
    # refused there (tests above)
    at = preview_on_capture("Server B uses Python 3.12 in production. " + "z" * MAX_NOTE_CHARS)
    assert len(at.text_area[0].value) == MAX_NOTE_CHARS
    assert "limit is 2,000" not in shown(at)                         # what was sent was within the limit
    assert rows(app)["observations"] == 1                            # a preview saves nothing


# ---------------- 2. Failed saves are never shown as saved ----------------

def not_saved(reason: str) -> str:
    return (f"No memory was saved: {reason}. The note itself may have been recorded (marked as failed), but no "
            "fact from it was stored and your memories are unchanged. Preview again to retry.")


@pytest.mark.parametrize("error", [sqlite3.OperationalError("database is locked"),
                                   sqlite3.DatabaseError("database disk image is malformed")])
def test_a_database_error_on_confirm_is_reported_and_nothing_is_saved(app, monkeypatch, error):
    at = preview_on_capture()
    before = rows(app)
    monkeypatch.setattr("ui.impact.commit", mock.Mock(side_effect=error))
    at.button(key="capture_confirm").click().run()
    assert not at.exception
    page = shown(at)
    assert not_saved(str(error)) in page
    assert "Saved to memory." not in page and "Nothing was saved" not in page
    assert "capture_confirm" not in [b.key for b in at.button]      # the preview is gone: no second attempt
    assert rows(app) == before


def test_a_failed_extraction_report_on_confirm_is_not_shown_as_saved(app, monkeypatch):
    at = preview_on_capture()
    before = rows(app)
    failed = IngestReport(7, "failed", error="Extraction failed unexpectedly (RuntimeError: bug).")
    monkeypatch.setattr("ui.impact.commit", mock.Mock(return_value=failed))
    at.button(key="capture_confirm").click().run()
    page = shown(at)
    assert not at.exception and "Saved to memory." not in page
    assert not_saved("Extraction failed unexpectedly (RuntimeError: bug)") in page
    assert rows(app) == before


def test_a_report_without_outcomes_is_not_shown_as_saved(app, monkeypatch):
    at = preview_on_capture()
    monkeypatch.setattr("ui.impact.commit", mock.Mock(return_value=IngestReport(7, "rules")))
    at.button(key="capture_confirm").click().run()
    page = shown(at)
    assert "Saved to memory." not in page and not_saved("no facts were found") in page


def test_a_value_error_on_confirm_is_reported(app, monkeypatch):
    at = preview_on_capture()
    monkeypatch.setattr("ui.impact.commit", mock.Mock(side_effect=ValueError("This preview found nothing to save.")))
    at.button(key="capture_confirm").click().run()
    page = shown(at)
    assert not at.exception and "Saved to memory." not in page
    assert not_saved("This preview found nothing to save") in page


def test_a_real_save_still_shows_success(app):
    at = preview_on_capture()
    at.button(key="capture_confirm").click().run()
    assert "Saved to memory." in shown(at) and rows(app)["memories"] == 2


def test_a_database_failure_mid_save_keeps_no_partial_change_and_marks_the_note_failed(conn):
    """Backs the failed-save message. Server Q is new, so its entity, memory, evidence, decision and history
    rows are all really written before the database fails; every one of them must be rolled back."""
    from memorymesh import memory
    from memorymesh.preview import commit
    result = preview(conn, "Server Q uses Python 3.12 in production.", "Ops", "verified", "2026-07-01", mode="rules")
    snapshot = {t: [tuple(r) for r in conn.execute(f"SELECT * FROM {t}")] for t in TABLES if t != "observations"}
    before = counts(conn)
    real_apply, inside = memory.apply_decision, {}

    def write_then_fail(c, *args, **kwargs):
        outcome = real_apply(c, *args, **kwargs)                 # the memory rows are written...
        inside.update(counts(c))
        raise sqlite3.OperationalError("disk I/O error")         # ...then the database fails

    with mock.patch.object(memory, "apply_decision", side_effect=write_then_fail):
        with pytest.raises(sqlite3.OperationalError, match="disk I/O error"):
            commit(conn, result)
    # The writes really happened inside the transaction
    assert inside["entities"] == before["entities"] + 1 and inside["memories"] == before["memories"] + 1
    assert inside["decisions"] > before["decisions"] and inside["evidence"] > before["evidence"]
    # ...and none of them remain
    assert {t: [tuple(r) for r in conn.execute(f"SELECT * FROM {t}")] for t in snapshot} == snapshot
    assert conn.execute("SELECT COUNT(*) FROM entities WHERE name = 'Server Q'").fetchone()[0] == 0
    # The note itself was stored first and is marked as failed, with the reason
    assert counts(conn)["observations"] == before["observations"] + 1
    note = conn.execute("SELECT * FROM observations ORDER BY id DESC LIMIT 1").fetchone()
    assert note["text"] == "Server Q uses Python 3.12 in production."
    assert note["extraction_method"] == "failed"
    assert note["extraction_error"] == ("Saving to memory failed (OperationalError: disk I/O error). "
                                        "No memory was changed.")


def test_a_failed_save_is_still_reported_if_marking_the_note_fails_too(conn):
    from memorymesh import memory
    with mock.patch.object(memory, "apply_decision", side_effect=sqlite3.OperationalError("database is locked")), \
            mock.patch.object(memory, "_record_save_failure", wraps=memory._record_save_failure) as record, \
            mock.patch.object(memory.logger, "exception") as logged:
        real_execute = conn.execute

        class Failing:                                           # every later UPDATE fails as well
            def __getattr__(self, name):
                return getattr(conn, name)

            def execute(self, sql, *a):
                if sql.startswith("UPDATE observations SET extraction_method = 'failed'"):
                    raise sqlite3.OperationalError("database is locked")
                return real_execute(sql, *a)

            def __enter__(self):
                return conn.__enter__()

            def __exit__(self, *exc):
                return conn.__exit__(*exc)

        with pytest.raises(sqlite3.OperationalError, match="database is locked"):
            memory.ingest(Failing(), "Server Q uses Python 3.12 in production.", "Ops", "verified", "2026-07-01",
                          mode="rules")
    assert record.call_count == 1 and logged.call_count == 1    # the original error still reaches the caller
    assert conn.execute("SELECT COUNT(*) FROM entities WHERE name = 'Server Q'").fetchone()[0] == 0


def test_a_real_database_failure_on_confirm_shows_the_accurate_message(app, monkeypatch):
    """End to end, without mocking commit(): the real save fails inside the memory transaction."""
    at = preview_on_capture("Server Q uses Python 3.12 in production.")
    before = rows(app)
    monkeypatch.setattr("memorymesh.memory.apply_decision",
                        mock.Mock(side_effect=sqlite3.OperationalError("database is locked")))
    at.button(key="capture_confirm").click().run()
    page = shown(at)
    assert not at.exception and "Saved to memory." not in page and not_saved("database is locked") in page
    after = rows(app)
    # The note is on record, with its source ('Me' is new here): both are stored before extraction
    assert after["observations"] == before["observations"] + 1 and after["sources"] == before["sources"] + 1
    unchanged = ("entities", "memories", "evidence", "decisions", "memory_history")
    assert {t: after[t] for t in unchanged} == {t: before[t] for t in unchanged}      # no fact was stored
    c = sqlite3.connect(str(app))
    assert c.execute("SELECT extraction_method FROM observations ORDER BY id DESC LIMIT 1").fetchone()[0] == "failed"
    c.close()


def review_app(app_path):
    c = db.connect(app_path)
    ingest(c, "Server A uses Python 3.11 in production.", "Ops", "verified", "2026-02-01", mode="rules")
    (item,) = open_reviews(c)
    c.close()
    st.cache_resource.clear()
    return item["id"]


@pytest.mark.parametrize("error, reason", [
    (sqlite3.OperationalError("database is locked"), "database is locked"),
    (ValueError("This item is not waiting for review."), "This item is not waiting for review"),
])
def test_save_decision_errors_are_reported_and_nothing_changes(app, monkeypatch, error, reason):
    item_id = review_app(app)
    before = rows(app)
    monkeypatch.setattr("memorymesh.memory.resolve_review", mock.Mock(side_effect=error))
    at = start("intelligence")
    at.button(key=f"save_{item_id}").click().run()
    assert not at.exception
    assert [e.value for e in at.error] == [f"Nothing was saved: {reason}. This item was not changed."]
    assert not at.success                                            # no success message of any kind
    assert rows(app) == before
    c = db.connect(app)
    assert [r["id"] for r in open_reviews(c)] == [item_id]          # still waiting for review
    c.close()


def test_save_decision_still_works(app):
    item_id = review_app(app)
    at = start("intelligence")
    at.button(key=f"save_{item_id}").click().run()
    assert not at.exception and not at.error
    c = db.connect(app)
    assert open_reviews(c) == []
    c.close()


# ---------------- 3. Gemini timeout and retry policy ----------------

def gemini_reply(payload_text, status=200):
    response = mock.Mock(status_code=status)
    response.json.return_value = {"candidates": [{"content": {"parts": [{"text": payload_text}]}}]}
    return response


def http_error(status, body_json=None, text=""):
    response = mock.Mock(status_code=status, text=text)
    if body_json is None:
        response.json.side_effect = ValueError("not JSON")
    else:
        response.json.return_value = body_json
    return response


@pytest.fixture
def ai(monkeypatch):
    monkeypatch.setattr(config, "GEMINI_API_KEY", "fake-key")
    with mock.patch("memorymesh.llm.requests.post") as post, mock.patch("memorymesh.llm.time.sleep") as sleep:
        yield post, sleep


def test_policy_values():
    assert (llm.CONNECT_TIMEOUT, llm.READ_TIMEOUT, llm.RETRY_WAIT, llm.ERROR_DETAIL_CHARS) == (5, 20, 2, 150)
    worst_case = 2 * (llm.CONNECT_TIMEOUT + llm.READ_TIMEOUT) + llm.RETRY_WAIT
    assert worst_case <= 52                                     # was about 99 s with 3 attempts


def test_the_split_timeout_is_sent(ai):
    post, _ = ai
    post.return_value = gemini_reply('{"ok": true}')
    assert llm.call_gemini("p") == {"ok": True}
    assert post.call_args.kwargs["timeout"] == (5, 20) and post.call_count == 1


@pytest.mark.parametrize("failure", [requests.Timeout("slow"), requests.ConnectionError("offline")])
def test_network_failures_are_tried_twice_with_one_wait(ai, failure):
    post, sleep = ai
    post.side_effect = failure
    with pytest.raises(llm.LLMError, match=r"after 2 attempts \(network problem"):
        llm.call_gemini("p")
    assert post.call_count == 2
    assert sleep.call_args_list == [mock.call(2)]                # only between the attempts


@pytest.mark.parametrize("status", [429, 500, 502, 503, 504])
def test_a_temporary_server_problem_then_success(ai, status):
    post, sleep = ai
    post.side_effect = [http_error(status), gemini_reply('{"ok": true}')]
    assert llm.call_gemini("p") == {"ok": True}
    assert post.call_count == 2 and sleep.call_count == 1


def test_rate_limited_twice_gives_up_after_two_calls(ai):
    post, sleep = ai
    post.return_value = http_error(429)
    with pytest.raises(llm.LLMError, match="HTTP 429"):
        llm.call_gemini("p")
    assert post.call_count == 2 and sleep.call_count == 1


@pytest.mark.parametrize("reply, message", [
    (http_error(200, body_json={"candidates": []}), "empty or blocked answer"),
    (http_error(200, body_json={"promptFeedback": {"blockReason": "SAFETY"}}), "empty or blocked answer"),
    (gemini_reply("not json"), "did not return valid JSON"),
])
def test_an_unusable_reply_is_not_retried(ai, reply, message):
    post, sleep = ai
    post.return_value = reply
    with pytest.raises(llm.LLMError, match=message):
        llm.call_gemini("p")
    assert post.call_count == 1 and sleep.call_count == 0


def test_a_client_error_is_not_retried_and_its_detail_is_capped(ai):
    post, sleep = ai
    detail = "API key not valid. Please pass a valid API key. " + "More text. " * 40
    post.return_value = http_error(400, body_json={"error": {"code": 400, "message": detail,
                                                             "details": [{"internal": "not for the user"}]}})
    with pytest.raises(llm.LLMError) as raised:
        llm.call_gemini("p")
    message = str(raised.value)
    shown_detail = message.split("HTTP 400: ", 1)[1]
    assert post.call_count == 1 and sleep.call_count == 0
    assert len(shown_detail) == 150 and shown_detail.endswith("…")
    assert shown_detail.startswith("API key not valid.") and "internal" not in message


def test_a_non_json_error_body_is_capped_on_one_line(ai):
    post, _ = ai
    post.return_value = http_error(403, text="<html>\n" + "denied " * 100 + "\n</html>")
    with pytest.raises(llm.LLMError) as raised:
        llm.call_gemini("p")
    detail = str(raised.value).split("HTTP 403: ", 1)[1]
    assert len(detail) <= 150 and "\n" not in detail


def test_a_short_error_detail_is_shown_whole(ai):
    post, _ = ai
    post.return_value = http_error(404, body_json={"error": {"message": "models/x is not found."}})
    with pytest.raises(llm.LLMError, match=r"^Gemini returned HTTP 404: models/x is not found\.$"):
        llm.call_gemini("p")


def test_auto_mode_still_falls_back_to_rules_after_the_retry(conn, ai):
    post, sleep = ai
    post.side_effect = requests.Timeout("slow")
    report = ingest(conn, "Server C uses Python 3.12 in production.", "Ops", "normal", "2026-02-01", mode="auto")
    assert report.method == "rules" and "AI unavailable" in report.warning and "after 2 attempts" in report.warning
    assert post.call_count == 2 and [o.claim.value for o in report.outcomes] == ["3.12"]


def test_llm_mode_reports_and_changes_nothing(conn, ai):
    post, _ = ai
    post.side_effect = requests.ConnectionError("offline")
    before = {t: n for t, n in counts(conn).items() if t not in ("observations", "sources")}
    report = ingest(conn, "Server A migrated to Python 3.12 in production.", "Ops", "normal", "2026-02-01",
                    mode="llm")
    assert report.error and "unavailable" in report.error
    assert {t: n for t, n in counts(conn).items() if t not in ("observations", "sources")} == before


@pytest.mark.parametrize("status", [429, 500, 502, 503, 504])
def test_every_retryable_status_is_tried_exactly_twice_with_one_2s_wait(ai, status):
    post, sleep = ai
    post.return_value = http_error(status)
    with pytest.raises(llm.LLMError, match=rf"after 2 attempts \(Gemini returned HTTP {status}"):
        llm.call_gemini("p")
    assert post.call_count == 2 and sleep.call_args_list == [mock.call(2)]


def test_a_retry_after_a_network_failure_waits_exactly_2_seconds_once(ai):
    post, sleep = ai
    post.side_effect = [requests.ConnectionError("offline"), gemini_reply('{"ok": true}')]
    assert llm.call_gemini("p") == {"ok": True}
    assert post.call_count == 2 and sleep.call_args_list == [mock.call(2)]
    assert all(c.kwargs["timeout"] == (5, 20) for c in post.call_args_list)   # same timeouts on the retry


@pytest.mark.parametrize("status", [400, 401, 403, 404, 413, 501])
def test_other_http_errors_are_tried_once_without_waiting(ai, status):
    post, sleep = ai
    post.return_value = http_error(status, body_json={"error": {"message": "nope"}})
    with pytest.raises(llm.LLMError, match=rf"^Gemini returned HTTP {status}: nope$"):
        llm.call_gemini("p")
    assert post.call_count == 1 and sleep.call_count == 0


def test_an_empty_text_part_is_not_retried(ai):
    post, sleep = ai
    post.return_value = http_error(200, body_json={"candidates": [{"content": {"parts": []}}]})
    with pytest.raises(llm.LLMError, match="empty or blocked answer"):
        llm.call_gemini("p")
    assert post.call_count == 1 and sleep.call_count == 0


@pytest.mark.parametrize("asked, calls", [(0, 1), (1, 2), (5, 2), (-3, 1)])
def test_a_caller_cannot_raise_the_attempt_count_above_two(ai, asked, calls):
    post, sleep = ai
    post.side_effect = requests.Timeout("slow")
    with pytest.raises(llm.LLMError, match=f"after {calls} attempt"):
        llm.call_gemini("p", retries=asked)
    assert post.call_count == calls and sleep.call_count == calls - 1


def test_the_default_is_one_retry():
    import inspect
    assert inspect.signature(llm.call_gemini).parameters["retries"].default == llm.MAX_RETRIES == 1


SECRET = "test-gemini-key-not-real-0001"


@pytest.mark.parametrize("reply", [
    http_error(400, body_json={"error": {"message": f"API key not valid: {SECRET}"}}),
    http_error(403, text=f"denied for key={SECRET} " + "x" * 300),
    http_error(400, body_json={"error": {"message": "y" * 140 + SECRET}}),        # key cut by the cap
])
def test_the_api_key_never_appears_in_an_error(monkeypatch, reply):
    monkeypatch.setattr(config, "GEMINI_API_KEY", SECRET)
    with mock.patch("memorymesh.llm.requests.post", return_value=reply), mock.patch("memorymesh.llm.time.sleep"):
        with pytest.raises(llm.LLMError) as raised:
            llm.call_gemini("p")
    message = str(raised.value)
    assert SECRET not in message and SECRET[:12] not in message
    assert len(message.split(": ", 1)[1]) <= 150


@pytest.mark.parametrize("failure", [requests.ConnectionError(f"https://x/?key={SECRET}"),
                                     requests.Timeout(f"read timed out ({SECRET})")])
def test_the_api_key_never_appears_after_network_failures(monkeypatch, failure):
    monkeypatch.setattr(config, "GEMINI_API_KEY", SECRET)
    with mock.patch("memorymesh.llm.requests.post", side_effect=failure), mock.patch("memorymesh.llm.time.sleep"):
        with pytest.raises(llm.LLMError) as raised:
            llm.call_gemini("p")
    assert SECRET not in str(raised.value) and raised.value.__cause__ is None


def test_the_key_is_sent_in_a_header_not_the_url(ai, monkeypatch):
    post, _ = ai
    monkeypatch.setattr(config, "GEMINI_API_KEY", SECRET)
    post.return_value = gemini_reply('{"ok": true}')
    llm.call_gemini("p")
    url = post.call_args.args[0]
    assert SECRET not in url and post.call_args.kwargs["headers"]["x-goog-api-key"] == SECRET


# ---------------- 4. Stored notes shown as plain text ----------------

@pytest.mark.parametrize("note", [
    "Server Z (production) uses Python 3.12 as of 2026-12-03.",
    "Correction: the migration happened on 2026-05-25.",
    "Server A migrated to Python 3.12 in production on 2026-06-01.",
    "I think Server B might run Python 3.11 - not sure (ask Ops).",
    "Time 09:30, ratio 3:2, a > b, 5% more & ticket #42.",
])
def test_ordinary_notes_are_unchanged(note):
    assert plain(note) == note


@pytest.mark.parametrize("note, expected", [
    ("Costs $5 and $10; $x^2$", r"Costs \$5 and \$10; \$x^2\$"),                         # no LaTeX
    ("**bold** _it_ ~~gone~~ `code`", r"\*\*bold\*\* \_it\_ \~\~gone\~\~ \`code\`"),      # no formatting
    ("[click](x) ![img](p.png)", r"\[click\](x) !\[img\](p.png)"),                       # no link, no image
    ("a | b", r"a \| b"),                                                                # no table
    ("back\\slash", "back\\\\slash"),                                                    # backslash kept
    ("<b>x</b> and <tag>", r"\<b>x\</b> and \<tag>"),
    (":red[alert] :blue-background[box]", r"\:red\[alert\] \:blue-background\[box\]"),   # no colour
    (":smile: :thumbs_up: :+1:", r":smile\: :thumbs\_up\: :+1\:"),                        # no emoji
    (":material/delete:", r":material\/delete:"),                                        # no icon
])
def test_markdown_and_streamlit_syntax_is_escaped(note, expected):
    assert plain(note) == expected


@pytest.mark.parametrize("line, expected", [
    ("# Heading", r"\# Heading"), ("- item", r"\- item"), ("+ item", r"\+ item"), ("> quote", r"\> quote"),
    ("---", r"\---"), ("=== x", r"\=== x"), ("1. first", r"1\. first"), ("2) two", r"2\) two"),
    ("  - indented", r"  \- indented"),
])
def test_line_start_markers_are_escaped(line, expected):
    assert plain(f"first line\n{line}") == f"first line  \n{expected}"


@pytest.mark.parametrize("value", ["3.12", "3.12.1", "2026-12-03", "1)x", "4.0 beta", "10.5%"])
def test_numbers_that_are_not_list_markers_are_unchanged(value):
    assert plain(value) == value


def test_line_breaks_are_kept():
    assert plain("one\ntwo") == "one  \ntwo"
    assert plain("one\r\ntwo\rthree") == "one  \ntwo  \nthree"
    assert plain("one\n\ntwo") == "one  \n   \ntwo"           # a blank line stays visible
    assert plain("  padded  \n") == "padded"
    assert plain(None) == "" and plain("") == ""


@pytest.mark.parametrize("note, address", [
    ("See https://example.invalid/path_x~y/a, then", "https://example.invalid/path_x~y/a"),
    ("Port http://host.example:8080/a_b?q=1&r=2#top here", "http://host.example:8080/a_b?q=1&r=2#top"),
    ("Visit www.example.invalid/q_r.", "www.example.invalid/q_r"),
    ("Mail ops_team+x@example.invalid now", "ops_team+x@example.invalid"),
    ("<https://example.invalid/auto>", "https://example.invalid/auto"),
])
def test_addresses_are_left_exactly_as_written(note, address):
    out = plain(note)
    assert address in out and "\\" not in out.split(address)[0][-1:]   # no backslash inside the address


@pytest.mark.parametrize("note, expected", [
    ("https://a.example/![x](https://b.example/p.png)", r"https://a.example/!\[x\](https://b.example/p.png)"),
    ("https://a.example/x)![y](https://b.example/p.png) end", r"https://a.example/x)!\[y\](https://b.example/p.png) end"),
    ("mail a@b.example/![i](https://c.example/p.png)", r"mail a@b.example/!\[i\](https://c.example/p.png)"),
    ("www.a.example/[t](https://evil.example/)", r"www.a.example/\[t\](https://evil.example/)"),
    ("http://a.example/:red[hi]", r"http://a.example/\:red\[hi\]"),
    ("www.a.example/:smile: and https://a.example/:material/delete:",
     r"www.a.example/:smile\: and https://a.example/:material\/delete:"),
    ("https://a.example/$x^2$ https://a.example/**b** https://a.example/`c`",
     r"https://a.example/\$x^2\$ https://a.example/\*\*b\*\* https://a.example/\`c\`"),
    ("https://a.example/path*x*", r"https://a.example/path\*x\*"),
])
def test_markdown_inside_an_address_is_escaped(note, expected):
    assert plain(note) == expected


def test_text_around_an_address_is_still_escaped():
    assert plain("**x** https://example.invalid/a_b **y**") == r"\*\*x\*\* https://example.invalid/a_b \*\*y\*\*"


HOSTILE = ("Server A uses Python 3.12 in production. ![x](http://example.invalid/p.png) $x^2$ :red[hi]"
           "\n# Big")


def hostile_app(app_path):
    c = db.connect(app_path)
    ingest(c, HOSTILE, "Ops", "verified", "2026-02-01", mode="rules")    # different value: held for review
    c.close()
    st.cache_resource.clear()


def assert_escaped(text):
    assert "![x](" not in text and "$x^2$" not in text and ":red[hi]" not in text
    assert r"!\[x\](http://example.invalid/p.png)" in text and r"\$x^2\$" in text and r"\:red\[hi\]" in text
    assert "  \n\\# Big" in text                                    # line break kept, heading escaped


@pytest.mark.parametrize("page", ["library", "overview", "intelligence"])
def test_pages_show_stored_notes_as_plain_text(app, page):
    hostile_app(app)
    at = start(page)
    assert_escaped(shown(at))


def test_the_evidence_panel_shows_the_note_as_plain_text(app):
    hostile_app(app)
    at = start("library")
    pick = next(s for s in at.selectbox if s.label == "Inspect evidence for")
    pick.set_value("M2").run()
    assert not at.exception
    original = [m.value for m in at.markdown if m.value.startswith("**Original text:**")]
    assert len(original) == 1
    assert_escaped(original[0])
    supporting = [m.value for m in at.markdown if m.value.startswith("- **Ops**")]
    assert supporting and all("![x](" not in s for s in supporting)


ODD_SOURCE = "Ops ![s](http://example.invalid/s.png) $s$"
ODD_NOTE = "Checked ![n](http://example.invalid/n.png) :red[n]\n# Not a heading"


def odd_names_app(app_path) -> int:
    """A source name, an AI-style extracted entity and value, and a reviewer note, all with Markdown in them."""
    c = db.connect(app_path)
    claim = {"entity": "Server *Q*", "attribute": "python_version", "value": "3.12_rc*", "scope": "prod_$x$",
             "claim_type": "statement"}
    ingest(c, "Server *Q* uses Python 3.12_rc* in prod_$x$.", ODD_SOURCE, "verified", "2026-01-01", mode="demo",
           demo_claims=[claim])
    ingest(c, "Server *Q* uses Python 3.13 in prod_$x$.", ODD_SOURCE, "verified", "2026-02-01", mode="demo",
           demo_claims=[{**claim, "value": "3.13"}])
    (item,) = open_reviews(c)
    from memorymesh.memory import resolve_review
    resolve_review(c, item["id"], "keep_both", ODD_NOTE)
    c.close()
    st.cache_resource.clear()
    return item["id"]


def assert_names_escaped(text):
    for raw in ("![s](", "$s$", "*Q*", "3.12_rc*", "$x$", "![n](", ":red[n]"):
        assert raw not in text, raw
    assert r"!\[s\](http://example.invalid/s.png) \$s\$" in text      # the source name, escaped


@pytest.mark.parametrize("page", ["library", "overview", "timeline"])
def test_pages_show_names_values_sources_and_reviewer_notes_as_plain_text(app, page):
    odd_names_app(app)
    at = start(page)
    if page == "timeline":
        next(s for s in at.selectbox if s.label == "Entity").set_value("Server *Q*").run()
    assert not at.exception
    text = shown(at) + " " + " ".join(h.value for h in at.subheader)
    assert_names_escaped(text)
    assert r"Server \*Q\*" in text and r"3.12\_rc\*" in text
    if page != "library":
        assert r"!\[n\](http://example.invalid/n.png) \:red\[n\]  " + "\n" + r"\# Not a heading" in text


@pytest.mark.parametrize("page", ["intelligence", "overview"])
def test_pages_with_a_pending_review_show_names_and_values_as_plain_text(app, page):
    c = db.connect(app)
    claim = {"entity": "Server *Q*", "attribute": "python_version", "value": "3.12_rc*", "scope": "production",
             "claim_type": "statement"}
    ingest(c, "Server *Q* uses Python 3.12_rc*.", ODD_SOURCE, "verified", "2026-01-01", mode="demo",
           demo_claims=[claim])
    ingest(c, "Server *Q* uses Python 3.13*b.", ODD_SOURCE, "verified", "2026-02-01", mode="demo",
           demo_claims=[{**claim, "value": "3.13*b"}])
    c.close()
    st.cache_resource.clear()
    text = shown(start(page))
    assert_names_escaped(text)
    assert "3.13*b" not in text
    if page == "intelligence":
        assert r"#### Ops !\[s\](http://example.invalid/s.png) \$s\$ says **3.13\*b**" in text
        assert r"SERVER \*Q\*" in text and r"### 3.12\_rc\*" in text
    else:                                                       # Home: 'Waiting for you'
        assert r"**Server \*Q\* · Python version** in *production*: is it now **3.13\*b**?" in text


def test_the_evidence_panel_shows_names_and_reviewer_notes_as_plain_text(app):
    odd_names_app(app)
    at = start("library")
    pick = next(s for s in at.selectbox if s.label == "Inspect evidence for")
    for option in pick.options:
        pick.set_value(option).run()
        assert not at.exception
        assert_names_escaped(shown(at))


def test_the_asked_question_is_shown_as_plain_text(app):
    at = start("ask")
    at.text_input[0].set_value("What is **Server A**'s $Python$ version? ![x](http://example.invalid/p.png)")
    next(b for b in at.button if b.label == "Ask").click().run()
    assert not at.exception
    assert r"What is \*\*Server A\*\*'s \$Python\$ version? !\[x\](http://example.invalid/p.png)" in shown(at)


# ---------------- 5. Ask-page answers: dynamic values escaped, the answer's own layout kept ----------------

ASK_SOURCE = "Ops ![s](http://example.invalid/s.png) $s$"
HOSTILE_VALUE = "![v](http://example.invalid/v.png)"


def _unescape(text: str) -> str:
    """Undo Markdown backslash escapes: what the reader sees once the escaped answer is rendered."""
    import re
    return re.sub(r"\\([!-/:-@\[-`{-~])", r"\1", text)


@pytest.fixture
def odd_memory():
    """Entity, scope, values, two sources and reviewer notes, all with Markdown in them. Claims come in
    through the normal pipeline (as an AI-extracted claim would) and reviews through resolve_review()."""
    from memorymesh.memory import resolve_review
    c = db.connect(":memory:")

    def add(value, day, source=ASK_SOURCE):
        claim = {"entity": "Server *Q*", "attribute": "python_version", "value": value, "scope": "prod_$x$",
                 "claim_type": "statement"}
        ingest(c, f"Server *Q* uses Python {value}.", source, "verified", day, mode="demo", demo_claims=[claim])

    add("3.12_rc*", "2026-01-01")                                               # M1, later historical
    add(HOSTILE_VALUE, "2026-02-01")                                            # M2, accepted from review
    (item,) = open_reviews(c)
    resolve_review(c, item["id"], "accept_new", "Note ![n](http://example.invalid/n.png) :red[n]")
    add(HOSTILE_VALUE, "2026-02-05", source="Wiki *w*")                         # a second source for M2
    add("4.0*", "2026-03-01")                                                   # M3, rejected by a reviewer
    (item,) = open_reviews(c)
    resolve_review(c, item["id"], "keep_existing", "Rejected $because$ **bold**")
    add("5.0_x_", "2026-04-01")                                                 # M4, waiting for review
    yield c
    c.close()


def _query(intent, **extra):
    from memorymesh.retrieval import Query
    return Query(question="q", entity="Server *Q*", attribute="python_version", scope="prod_$x$", intent=intent,
                 **extra)


QUERIES = [
    ("current", {}), ("as_of", {"date": "2026-02-10"}), ("known_at", {"date": "2026-02-10"}), ("history", {}),
    ("ever", {"value": "4.0*"}), ("ever", {"value": HOSTILE_VALUE}), ("ever", {"value_candidates": ["*a*", "$b$"]}),
    ("review", {}),
]
RAW_FRAGMENTS = ("Server *Q*", "prod_$x$", "3.12_rc*", "![v](", "![s](", "$s$", "Wiki *w*", "4.0*", "5.0_x_",
                 "$because$", "**bold**", "*a*", "$b$")


@pytest.mark.parametrize("intent, extra", QUERIES, ids=[f"{i}-{n}" for n, (i, _) in enumerate(QUERIES)])
def test_every_answer_type_escapes_stored_values_and_keeps_its_layout(odd_memory, intent, extra):
    from memorymesh.retrieval import build_answer
    as_stored = build_answer(odd_memory, _query(intent, **extra))
    escaped = build_answer(odd_memory, _query(intent, **extra), escape=plain)
    assert escaped.facts == as_stored.facts                   # the same facts: no retrieval decision changed
    for fragment in RAW_FRAGMENTS:
        assert fragment not in escaped.text, fragment
    # Once rendered, the reader sees exactly the stored text in exactly the same template
    assert _unescape(escaped.text) == as_stored.text
    # The template's own Markdown is kept: citations, list items and (where the template uses it) bold
    import re
    assert re.findall(r"\[M\d+\]", escaped.text) == re.findall(r"\[M\d+\]", as_stored.text) != []
    assert [l[:2] for l in escaped.text.splitlines()] == [l[:2] for l in as_stored.text.splitlines()]
    assert escaped.text.count("**") == as_stored.text.count("**") - as_stored.text.count("**bold**") * 2


def test_the_default_answer_is_exactly_as_stored(odd_memory):
    """Other callers (evaluation, the demo checks, the command line) are unaffected."""
    from memorymesh.retrieval import build_answer
    text = build_answer(odd_memory, _query("current")).text
    assert f"**{HOSTILE_VALUE}**" in text and "2 sources: Ops ![s](http://example.invalid/s.png) $s$, Wiki *w*" in text


def test_escaped_answers_show_the_expected_text(odd_memory):
    from memorymesh.retrieval import build_answer
    current = build_answer(odd_memory, _query("current"), escape=plain).text
    assert current.splitlines()[1] == (
        r"- Server \*Q\* (prod\_\$x\$) · Python version = **!\[v\](http://example.invalid/v.png)** since 2026-02-01 "
        r"(approx.) [M2] (2 sources: Ops !\[s\](http://example.invalid/s.png) \$s\$, Wiki \*w\*)")
    rejected = build_answer(odd_memory, _query("ever", value="4.0*"), escape=plain).text
    assert r"Reviewer note: Rejected \$because\$ \*\*bold\*\*" in rejected               # the reviewer note
    unknown = build_answer(odd_memory, _query("current", unknown_entities=["Host *Z*"]), escape=plain).text
    assert unknown == r"I have no memory about Host \*Z\*. I won't guess. Ask about Server \*Q\* on its own to see " \
                      "what is recorded for it."


def test_ordinary_answers_are_unchanged_by_escaping():
    """Every demo question: with ordinary data the escaped answer is identical to the stored one."""
    from memorymesh import demo
    from memorymesh.retrieval import ask
    c = db.connect(":memory:")
    for event in demo.load_events():
        demo.run_event(c, event)
    questions = [q["question"] for q in demo.load_questions()]
    assert questions
    for question in questions:
        assert ask(c, question, escape=plain).text == ask(c, question).text, question
    c.close()


def test_the_ai_introduction_is_escaped_and_the_answer_below_it_is_unchanged(odd_memory):
    from memorymesh import retrieval
    answer = retrieval.build_answer(odd_memory, _query("current"), escape=plain)
    with mock.patch.object(retrieval, "call_gemini", return_value="Here is *what* memory has recorded"):
        polished = retrieval.polish_with_ai(odd_memory, answer, escape=plain)
    assert polished.polished
    assert polished.text == r"Here is \*what\* memory has recorded" + "\n\n" + answer.text


def test_the_ask_page_escapes_stored_values_in_the_answer(app):
    c = db.connect(app)
    claim = {"entity": "Server Q", "attribute": "python_version", "value": HOSTILE_VALUE, "scope": "production",
             "claim_type": "statement"}
    ingest(c, "Server Q uses Python 3.12 in production.", ASK_SOURCE, "verified", "2026-01-01", mode="demo",
           demo_claims=[claim])
    c.close()
    st.cache_resource.clear()
    at = start("ask")
    at.text_input[0].set_value("What Python version does Server Q use in production?")
    next(b for b in at.button if b.label == "Ask").click().run()
    assert not at.exception
    answers = [m.value for m in at.markdown if m.value.startswith("Current memory:")]
    assert answers == [
        "Current memory:\n- Server Q (production) · Python version = **!\\[v\\](http://example.invalid/v.png)** "
        "since 2026-01-01 (approx.) [M2] (source: Ops !\\[s\\](http://example.invalid/s.png) \\$s\\$)"]
