"""Stage 4D-2A: Confirm and save (ui/impact.py) under rapid clicks, for its three workflows: "Add something to
remember" (capture), "See what will change" (impact) and "Link two subjects" (link). AppTest, temporary
databases only, rules extraction, no network.

In the browser, a further click while Confirm's callback runs queues a rerun; Streamlit raises it at the next
st.session_state access, even inside the callback, and skips the rest of it. With fast reruns the next run
then starts in a new thread while the stopped one carries on saving. These tests queue the same request at
the same moments with Streamlit's own API, and play the stopped thread with impact._save on a real thread.
"""
import datetime
import sqlite3
import threading
from unittest import mock

import pytest
import streamlit as st
from streamlit.testing.v1 import AppTest

from memorymesh import config, db
from memorymesh.memory import ingest
from ui import impact, state

TDS, IA = "The Test Database Server", "Inventory Application"
MIGRATION = "Server A migrated to Python 3.12 in production on 2026-06-01."
FLOWS = ["capture", "impact", "link"]
SAVED = "Saved to memory."


def fact(conn, entity, attribute, value, scope, at):
    report = ingest(conn, f"{entity} {attribute} {value}", "Ops", "verified", at, mode="demo",
                    demo_claims=[{"entity": entity, "attribute": attribute, "value": value, "scope": scope}])
    assert not report.error


@pytest.fixture(autouse=True)
def no_ai():
    with mock.patch("memorymesh.llm.requests.post") as post:
        yield
    assert post.call_count == 0, "no AI request may be made"


@pytest.fixture
def real(tmp_path, monkeypatch):
    real, sandbox = tmp_path / "real.db", tmp_path / "demo.db"
    monkeypatch.setattr(config, "DB_PATH", real)
    monkeypatch.setattr(config, "DEMO_DB_PATH", sandbox)
    monkeypatch.setattr(config, "EXTRACTION_MODE", "rules")
    for path in (real, sandbox):
        conn = db.connect(path)
        ingest(conn, "Server A uses Python 3.10 in production.", "Ops", "verified", "2026-01-01", mode="rules")
        conn.close()
    conn = db.connect(real)
    fact(conn, TDS, "python_version", "3.12", "production", "2026-12-05T00:01:00")
    fact(conn, IA, "nodejs_version", "22", "production", "2026-12-05T00:01:30")
    conn.close()
    st.cache_resource.clear()
    yield real
    st.cache_resource.clear()


def rows(path) -> dict:
    st.cache_resource.clear()
    conn = sqlite3.connect(str(path))
    try:
        return {t: conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
                for t in ("observations", "memories", "evidence", "decisions", "memory_history")}
    finally:
        conn.close()


def previewed(flow) -> AppTest:
    at = AppTest.from_file(str(config.ROOT / "app.py"), default_timeout=60).run()
    if flow == "link":
        at.switch_page("app_pages/capture.py").run()
        at.segmented_control(key="capture_mode").set_value("link").run()
        at.selectbox(key="link_dependent").set_value(IA)
        at.selectbox(key="link_upstream").set_value(TDS)
        control = at.segmented_control(key="link_scope")
        if control.value != "production":
            control.set_value("production")
        at.button(key="link_submit").click().run()
    else:
        at.switch_page(f"app_pages/{flow}.py").run()
        at.text_area[0].set_value(MIGRATION)
        at.date_input[0].set_value(datetime.date(2026, 7, 1))
        at.get("form_submit_button")[0].click().run()
    assert not at.exception, at.exception
    assert f"{flow}_confirm" in keys(at)
    return at


def keys(at) -> list:
    return [b.key for b in at.button]


def confirm(at, flow) -> AppTest:
    at.button(key=f"{flow}_confirm").click().run()
    return at


def errors(at) -> list:
    return [e.value for e in at.error]


def queue_rerun(click=True):
    """A further click on the same button (click=True: the interaction's widget states, Confirm's trigger
    included) or any other rerun (click=False), queued for this session while the callback runs."""
    from streamlit.runtime.scriptrunner_utils.script_requests import RerunData
    from streamlit.runtime.scriptrunner_utils.script_run_context import get_script_run_ctx
    ctx = get_script_run_ctx()
    states = ctx.session_state._state._current_interaction_widget_states if click else None
    assert not click or states is not None                             # we are inside a callback
    assert ctx.script_requests.request_rerun(RerunData(query_string=ctx.query_string, widget_states=states,
                                                       page_script_hash=ctx.page_script_hash))


def interrupt(monkeypatch, moment, calls, click=True):
    """Queue a rerun at `moment`: 'before' (Confirm reads its store, before the claim), 'claim', 'during'
    (inside the write lock) or 'after' (the save has just returned)."""
    def once():
        if not calls:
            calls.append(moment)
            queue_rerun(click)
    if moment == "before":
        real_store = state.current_store
        monkeypatch.setattr(state, "current_store", lambda: (once(), real_store())[1])
    elif moment == "claim":
        real_claim = impact._Attempt.claim
        monkeypatch.setattr(impact._Attempt, "claim", lambda self: (once(), real_claim(self))[1])
    elif moment == "during":
        real_writer = state.write_connection
        monkeypatch.setattr(state, "write_connection", lambda store: (once(), real_writer(store))[1])
    else:
        real_commit = impact.commit

        def commit(conn, result):
            try:
                return real_commit(conn, result)
            finally:                                               # returned or raised: just after it
                once()
        monkeypatch.setattr(impact, "commit", commit)


def no_attempt_left(at, flow):
    return all(f"{flow}_{k}" not in at.session_state for k in ("preview", "attempt", "link"))


# ---------------- a further click at every moment: one save, the result shown ----------------

@pytest.mark.parametrize("moment", ["before", "claim", "during", "after"])
@pytest.mark.parametrize("flow", FLOWS)
def test_a_further_click_keeps_the_result_and_saves_once(real, monkeypatch, flow, moment):
    at = previewed(flow)
    monkeypatch.setattr(impact, "SAVE_WAIT_SECONDS", 2)                # a lost save would show "Saving…" quickly
    start, calls = rows(real), []
    interrupt(monkeypatch, moment, calls)
    confirm(at, flow)
    assert calls == [moment]                                           # the further click was really queued
    assert not at.exception, at.exception
    assert [s.value for s in at.success] == [SAVED], (errors(at), [i.value for i in at.info])
    after = rows(real)
    assert after["observations"] == start["observations"] + 1 and after["memories"] > start["memories"] - 1
    assert f"{flow}_confirm" not in keys(at) and no_attempt_left(at, flow)
    at.run()                                                           # later runs save nothing more
    assert rows(real) == after and not at.exception


# ---------------- refusals and failures keep their message ----------------

@pytest.mark.parametrize("moment", ["claim", "during", "after"])
@pytest.mark.parametrize("flow", FLOWS)
def test_a_further_click_during_a_refused_save_keeps_the_refusal(real, monkeypatch, flow, moment):
    at = previewed(flow)
    conn = db.connect(real)                                            # memory changes after the preview
    ingest(conn, "Server Z uses Python 3.9 in staging.", "Ops", "verified", "2026-02-01", mode="rules")
    conn.close()
    start, calls = rows(real), []
    interrupt(monkeypatch, moment, calls)
    confirm(at, flow)
    assert calls == [moment] and not at.exception
    assert not at.success
    assert any(e.startswith("Nothing was saved. Memory changed after this preview") for e in errors(at)), errors(at)
    assert rows(real) == start and f"{flow}_confirm" not in keys(at) and no_attempt_left(at, flow)


@pytest.mark.parametrize("moment", ["claim", "during", "after"])
@pytest.mark.parametrize("flow", FLOWS)
def test_a_further_click_during_a_failed_save_keeps_the_failure(real, monkeypatch, flow, moment):
    at = previewed(flow)
    start, calls = rows(real), []
    monkeypatch.setattr(impact, "commit", mock.Mock(side_effect=sqlite3.OperationalError("database is locked")))
    interrupt(monkeypatch, moment, calls)
    confirm(at, flow)
    assert calls == [moment] and not at.exception
    assert not at.success and any(e.startswith("No memory was saved: database is locked") for e in errors(at))
    assert rows(real) == start and f"{flow}_confirm" not in keys(at)


def test_an_unexpected_error_is_reported_on_the_next_run_and_never_as_saved(real, monkeypatch):
    at = previewed("capture")
    start = rows(real)
    monkeypatch.setattr(impact, "commit", mock.Mock(side_effect=RuntimeError("bug")))
    confirm(at, "capture")
    assert at.exception                                                # Streamlit shows the error itself
    at.run()
    assert not at.success
    assert any("unexpected error (RuntimeError: bug)" in e for e in errors(at)), errors(at)
    assert rows(real) == start and no_attempt_left(at, "capture")


# ---------------- a rerun before the claim: the preview is kept, never silently dropped ----------------

@pytest.mark.parametrize("flow", FLOWS)
def test_a_rerun_before_the_claim_keeps_the_preview(real, monkeypatch, flow):
    at = previewed(flow)
    start, calls = rows(real), []
    interrupt(monkeypatch, "before", calls, click=False)               # another rerun, not a further Confirm
    confirm(at, flow)
    assert calls == ["before"] and not at.exception
    assert rows(real) == start and not at.success and not errors(at)
    assert f"{flow}_confirm" in keys(at)                               # still there: nothing lost
    confirm(at, flow)                                                  # the next click (no rerun queued now)
    assert [s.value for s in at.success] == [SAVED] and rows(real)["observations"] == start["observations"] + 1


# ---------------- fast reruns: the next run starts while the stopped one is saving ----------------

def save_in_another_thread(at, flow, monkeypatch, hold_seconds):
    attempt = at.session_state[f"{flow}_attempt"]
    entered, release = threading.Event(), threading.Event()
    real_commit = impact.commit

    def slow_commit(conn, result):
        entered.set()
        release.wait(hold_seconds)
        return real_commit(conn, result)
    monkeypatch.setattr(impact, "commit", slow_commit)
    assert attempt.claim()                                             # the click the stopped run took
    saver = threading.Thread(target=impact._save, args=(attempt, True))
    saver.start()
    assert entered.wait(10)                                            # saving, inside the write lock
    return saver, release


@pytest.mark.parametrize("flow", FLOWS)
def test_a_new_run_waits_for_a_save_still_running_in_the_stopped_run(real, monkeypatch, flow):
    at = previewed(flow)
    start = rows(real)
    saver, release = save_in_another_thread(at, flow, monkeypatch, hold_seconds=10)
    threading.Timer(1.0, release.set).start()                          # finishes while the new run waits
    at.run()                                                           # the new run
    saver.join(10)
    assert not at.exception, at.exception
    assert [s.value for s in at.success] == [SAVED]
    assert rows(real)["observations"] == start["observations"] + 1
    assert f"{flow}_confirm" not in keys(at) and no_attempt_left(at, flow)
    with state.write_connection(state.MY_MEMORY):                       # the write lock was released
        pass


def test_a_save_outlasting_the_wait_says_so_then_shows_the_result(real, monkeypatch):
    at = previewed("capture")
    start = rows(real)
    monkeypatch.setattr(impact, "SAVE_WAIT_SECONDS", 0.5)
    saver, release = save_in_another_thread(at, "capture", monkeypatch, hold_seconds=10)
    at.run()                                                           # gives up waiting
    assert not at.exception, at.exception
    assert any("still being saved" in i.value for i in at.info)
    assert not at.success and not errors(at) and "capture_confirm" not in keys(at)
    assert "capture_cancel" not in keys(at)                            # nor can it be discarded meanwhile
    release.set()
    saver.join(10)
    at.run()
    assert [s.value for s in at.success] == [SAVED]
    assert rows(real)["observations"] == start["observations"] + 1


def test_a_claimed_preview_cannot_be_saved_again(real, monkeypatch):
    at = previewed("capture")
    start = rows(real)
    monkeypatch.setattr(impact, "SAVE_WAIT_SECONDS", 0.5)
    assert at.session_state["capture_attempt"].claim()                 # taken by another run (never finishing)
    confirm(at, "capture")
    assert rows(real) == start and not at.success
    assert "capture_confirm" not in keys(at) and any("still being saved" in i.value for i in at.info)


def discard_click():                     # AppTest script: Discard's callback, delivered during a save
    from ui import impact
    impact._cancel("capture")


def test_discard_cannot_drop_a_preview_being_saved(real):
    at = previewed("capture")
    attempt = at.session_state["capture_attempt"]
    assert attempt.claim()                                             # being saved
    clicks = AppTest.from_function(discard_click, default_timeout=30)
    clicks.session_state["capture_attempt"] = attempt
    clicks.session_state["capture_preview"] = at.session_state["capture_preview"]
    clicks.run()
    assert not clicks.exception
    assert clicks.session_state["capture_attempt"] is attempt and clicks.session_state["capture_preview"]


def test_every_preview_is_registered_with_its_attempt(real):
    for flow in FLOWS:
        at = previewed(flow)
        attempt = at.session_state[f"{flow}_attempt"]
        assert isinstance(attempt, impact._Attempt) and attempt.result is at.session_state[f"{flow}_preview"][1]
        assert not attempt.claimed and not attempt.finished.is_set()
