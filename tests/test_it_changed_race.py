"""Stage 4D-3: "Confirm change" (ui/it_changed.py) under rapid clicks and overlapping runs: the Stage 4D-2 / 4D-2A
race pattern, tested the same way. AppTest, temporary databases only, rules extraction, no network.

In the browser, a further click while Confirm's callback runs queues a rerun; Streamlit raises it at the next
st.session_state access, even inside the callback, and abandons the rest of it. With fast reruns (the default)
the next run starts at once in a new thread while the stopped one carries on with the save. These tests queue the
same request with Streamlit's own API at each moment, and play the stopped run's thread with it_changed._save.
"""
import sqlite3
import threading

import pytest
import streamlit as st

from memorymesh import db, it_changed as ic, memory
from ui import it_changed, state

from test_it_changed_ui import (CARD, PICKER_OPEN, body, card, check, confirm, dump, fill, k, keys, metrics,  # noqa: F401
                                no_success, note, ok, open_page, paths, start, status, through_check)

SAVED = "Saved: M2 changed"


def queue_another_click():
    from streamlit.runtime.scriptrunner_utils.script_requests import RerunData
    from streamlit.runtime.scriptrunner_utils.script_run_context import get_script_run_ctx
    ctx = get_script_run_ctx()
    clicked = ctx.session_state._state._current_interaction_widget_states
    assert clicked is not None                                          # we are inside a callback
    assert ctx.script_requests.request_rerun(RerunData(query_string=ctx.query_string, widget_states=clicked,
                                                       page_script_hash=ctx.page_script_hash))


def interrupt(monkeypatch, moment, calls):
    """Queue another click at `moment`: 'before' (while the callback reads the held change), 'claim', 'during'
    (inside the write lock, while the save runs) or 'after' (the save has just returned)."""
    if moment == "claim":
        real_claim = it_changed._Result.claim

        def claim(self):
            if not calls:
                calls.append("claim")
                queue_another_click()
            return real_claim(self)
        monkeypatch.setattr(it_changed._Result, "claim", claim)
    elif moment == "before":
        real_store = it_changed._store

        def store():
            if not calls:
                calls.append("before")
                queue_another_click()
            return real_store()
        monkeypatch.setattr(it_changed, "_store", store)
    elif moment == "during":
        real_writer = state.write_connection

        def writer(store):
            calls.append("during")
            if calls.count("during") == 1:
                queue_another_click()
            return real_writer(store)
        monkeypatch.setattr(state, "write_connection", writer)
    else:
        real_commit = ic.commit_it_changed

        def commit(open_writer, prepared):
            try:
                return real_commit(open_writer, prepared)
            finally:
                calls.append("after")
                if calls.count("after") == 1:
                    queue_another_click()
        monkeypatch.setattr(ic, "commit_it_changed", commit)


def rows(paths) -> dict:
    c = sqlite3.connect(str(paths["workspace"]))
    try:
        return {t: c.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
                for t in ("observations", "evidence", "decisions", "memory_history", "memories", "sources")}
    finally:
        c.close()


ONE_SAVE = {"observations": 1, "evidence": 1, "decisions": 1, "memory_history": 2, "memories": 1, "sources": 1}


@pytest.mark.parametrize("moment", ["before", "claim", "during", "after"])
def test_a_click_arriving_during_the_save_keeps_the_result_and_saves_once(paths, monkeypatch, moment):
    at = through_check()
    monkeypatch.setattr(it_changed, "SAVE_WAIT_SECONDS", 2)
    start_rows, calls = rows(paths), []
    interrupt(monkeypatch, moment, calls)
    confirm(at)
    assert calls                                                       # the extra click was really queued
    assert at.success and at.success[0].proto.title == SAVED, body(at.error)
    assert {t: rows(paths)[t] - start_rows[t] for t in start_rows} == ONE_SAVE
    assert it_changed.OPEN_KEY not in at.session_state and it_changed.HELD_KEY not in at.session_state
    assert not at.text_input and keys(at) == [it_changed.PREFIX + "dismiss"] + card(3) + [PICKER_OPEN]
    at.run()
    assert at.success and at.success[0].proto.title == SAVED
    at.sidebar.radio(key=state.WORKSPACE_KEY).set_value(state.STANDARD).run()
    assert not [key for key in at.session_state if str(key).startswith(state.ACTION_STATE_PREFIX)]


@pytest.mark.parametrize("moment", ["claim", "during", "after"])
def test_a_click_arriving_during_a_refused_save_keeps_the_refusal(paths, monkeypatch, moment):
    at = through_check()
    c = db.connect(paths["workspace"])
    note(c, "App Atlas uses Python 3.11 in staging.")                  # makes the checked change stale
    c.close()
    before, calls = dump(paths["workspace"]), []
    interrupt(monkeypatch, moment, calls)
    confirm(at)
    assert calls
    no_success(at)
    titles = [e.proto.title for e in at.error]
    assert titles == ["Memory changed since the check: nothing was saved"] * 2, titles   # banner, and the form
    assert dump(paths["workspace"]) == before
    assert k(CARD, 2, "confirm") not in keys(at) and not at.text_input(key=k(CARD, 2, "value")).disabled


@pytest.mark.parametrize("moment", ["during", "after"])
def test_a_click_arriving_during_a_failed_save_keeps_the_failure(paths, monkeypatch, moment):
    at = through_check()
    before, calls = dump(paths["workspace"]), []
    real_commit, used = ic.commit, []

    def failing(conn, result):
        used.append(1)
        if len(used) == 2:                                              # the real save (1 is the forecast copy)
            monkeypatch.setattr(memory, "_history", lambda *a, **k: (_ for _ in ()).throw(
                sqlite3.OperationalError("disk I/O error")))
        return real_commit(conn, result)
    monkeypatch.setattr(ic, "commit", failing)
    interrupt(monkeypatch, moment, calls)
    confirm(at)
    assert calls
    no_success(at)
    assert at.error and at.error[0].proto.title == "Database error: nothing was saved"
    assert dump(paths["workspace"]) == before


def test_an_unexpected_error_is_reported_as_unknown_never_as_saved(paths, monkeypatch):
    at = through_check()
    monkeypatch.setattr(ic, "commit_it_changed", lambda *a: (_ for _ in ()).throw(RuntimeError("a real bug")))
    at.button(key=k(CARD, 2, "confirm")).click().run()
    no_success(at)
    result = at.session_state[it_changed.OUTCOME_KEY]
    assert result.finished.is_set() and result.outcome.status == it_changed.UNKNOWN
    assert "not known" in result.outcome.message


# ---------------- fast reruns: the next run starts while the stopped run is still saving ----------------

def save_in_another_thread(at, monkeypatch, hold_seconds):
    store, place, memory_id, prepared, result = at.session_state[it_changed.HELD_KEY]
    entered, release = threading.Event(), threading.Event()
    real_commit, used = ic.commit, []

    def slow_commit(conn, prepared_result):
        used.append(1)
        if len(used) == 2:                                              # the real save, inside the lock
            entered.set()
            release.wait(hold_seconds)
        return real_commit(conn, prepared_result)
    monkeypatch.setattr(ic, "commit", slow_commit)
    assert result.claim()                                              # the click the stopped run took
    saver = threading.Thread(target=it_changed._save, args=(result, store, memory_id, prepared, True))
    saver.start()
    assert entered.wait(20)
    return saver, release, result


def test_a_new_run_waits_for_a_save_still_running_in_the_stopped_run(paths, monkeypatch):
    at = through_check()
    start_rows = rows(paths)
    saver, release, result = save_in_another_thread(at, monkeypatch, hold_seconds=10)
    threading.Timer(1.0, release.set).start()
    at.run()                                                           # the new run
    saver.join(20)
    assert not at.exception, at.exception
    assert at.success and at.success[0].proto.title == SAVED
    assert metrics(at)["Need revalidation"] == "1"                     # the trace came after the save
    assert {t: rows(paths)[t] - start_rows[t] for t in start_rows} == ONE_SAVE
    assert it_changed.HELD_KEY not in at.session_state and it_changed.OPEN_KEY not in at.session_state


def test_a_save_outlasting_the_wait_says_so_and_shows_the_result_next_run(paths, monkeypatch):
    at = through_check()
    monkeypatch.setattr(it_changed, "SAVE_WAIT_SECONDS", 0.5)
    saver, release, result = save_in_another_thread(at, monkeypatch, hold_seconds=20)
    at.run()
    assert not at.exception, at.exception
    assert at.main.info and at.main.info[0].proto.title == "Saving…"
    no_success(at)
    assert status(paths["workspace"], 2) == "active"                  # nothing claimed as saved yet
    assert k(CARD, 2, "confirm") not in keys(at)                       # the claimed one cannot be clicked again
    release.set()
    saver.join(20)
    at.run()
    assert at.success and at.success[0].proto.title == SAVED and status(paths["workspace"], 2) == "historical"


def test_a_claimed_change_cannot_be_saved_again(paths, monkeypatch):
    at = through_check()
    monkeypatch.setattr(it_changed, "SAVE_WAIT_SECONDS", 0.5)
    held = at.session_state[it_changed.HELD_KEY]
    assert held[4].claim()                                             # taken by another run (never finishing)
    confirm(at)
    assert status(paths["workspace"], 2) == "active" and not at.success
    assert k(CARD, 2, "confirm") not in keys(at)
    assert [i.proto.title for i in at.main.info] == ["Saving…"]


def test_while_saving_the_form_offers_nothing_that_could_drop_the_save(paths, monkeypatch):
    at = through_check()
    monkeypatch.setattr(it_changed, "SAVE_WAIT_SECONDS", 0.5)
    saver, release, result = save_in_another_thread(at, monkeypatch, hold_seconds=20)
    at.run()
    assert not at.exception, at.exception
    assert not [b for b in keys(at) if b.startswith(it_changed.key(CARD, 2, ""))]   # no Check, Edit, Cancel
    assert "is being saved" in " ".join(m.value for m in at.markdown) and not at.text_input
    assert at.button(key=PICKER_OPEN)
    at.selectbox(key=it_changed.PICK_KEY).set_value(3).run()
    at.button(key=PICKER_OPEN).click().run()                           # another form cannot open meanwhile
    assert at.session_state[it_changed.OPEN_KEY] == (CARD, 2) and "still being saved" in " ".join(
        c.value for c in at.caption)
    assert at.session_state[it_changed.HELD_KEY][4] is result
    release.set()
    saver.join(20)
    at.run()
    assert at.success and at.success[0].proto.title == SAVED


def test_switching_workspace_during_a_save_shows_its_result_nowhere_else(paths, monkeypatch):
    before_mine = dump(paths["mine"])
    at = through_check()
    saver, release, result = save_in_another_thread(at, monkeypatch, hold_seconds=20)
    at.sidebar.radio(key=state.WORKSPACE_KEY).set_value(state.STANDARD).run()
    release.set()
    saver.join(20)
    at.run()
    no_success(ok(at))                                                  # never on the Standard workspace
    assert not [key for key in at.session_state if str(key).startswith(state.ACTION_STATE_PREFIX)]
    assert result.outcome.ok and status(paths["workspace"], 2) == "historical"   # saved on its own store
    assert dump(paths["mine"]) == before_mine
    at.sidebar.radio(key=state.WORKSPACE_KEY).set_value(state.DEPENDENCY).run()
    at.switch_page("app_pages/revalidation.py").run()
    no_success(ok(at))                                                  # the old banner is gone for good
    assert metrics(at)["Need revalidation"] == "1"                     # the page shows the saved change
