"""Stage 4D-4: "Defer review" and "Review now" (ui/review_later.py) under rapid clicks and overlapping runs: the
Stage 4D-2 / 4D-2A / 4D-3 race pattern, tested the same way. AppTest, temporary databases only, rules extraction,
no network.

In the browser, a further click while a callback runs queues a rerun; Streamlit raises it at the next
st.session_state access, even inside the callback, and abandons the rest of it. With fast reruns the next run starts
at once while the stopped one carries on with the save. These tests queue the same request with Streamlit's own API
at each moment, and play the stopped run's thread with review_later._save.
"""
import sqlite3
import threading

import pytest

from memorymesh import review_later as rl
from ui import review_later, state

from test_it_changed_ui import PICKER_OPEN, body, card, dump, keys, metrics, no_success, ok, open_page, paths  # noqa: F401
from test_it_changed_race import queue_another_click
from test_review_later_ui import deferred_card, k, open_form, rows

SAVED = "Review later: M2"


def interrupt(monkeypatch, moment, calls, backend="defer_review"):
    """Queue another click at `moment`: 'before' (while the callback reads session state), 'claim', 'during'
    (inside the write lock, while the save runs) or 'after' (the save has just returned)."""
    if moment == "claim":
        real_claim = review_later._Result.claim

        def claim(self):
            if not calls:
                calls.append("claim")
                queue_another_click()
            return real_claim(self)
        monkeypatch.setattr(review_later._Result, "claim", claim)
    elif moment == "before":
        real_store = review_later._store

        def store():
            if not calls:
                calls.append("before")
                queue_another_click()
            return real_store()
        monkeypatch.setattr(review_later, "_store", store)
    elif moment == "during":
        real_writer = state.write_connection

        def writer(store):
            calls.append("during")
            if calls.count("during") == 1:
                queue_another_click()
            return real_writer(store)
        monkeypatch.setattr(state, "write_connection", writer)
    else:
        real = getattr(rl, backend)

        def wrapped(*args, **kwargs):
            try:
                return real(*args, **kwargs)
            finally:
                calls.append("after")
                if calls.count("after") == 1:
                    queue_another_click()
        monkeypatch.setattr(rl, backend, wrapped)


def counts(paths) -> dict:
    c = sqlite3.connect(str(paths["workspace"]))
    try:
        return {t: c.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
                for t in ("review_deferrals", "observations", "evidence", "decisions", "memory_history", "memories",
                          "sources")}
    finally:
        c.close()


ONE_ROW = {"review_deferrals": 1, "observations": 0, "evidence": 0, "decisions": 0, "memory_history": 0,
           "memories": 0, "sources": 0}


def click_defer(at, memory_id=2):
    at.button(key=k(memory_id, "confirm")).click().run()
    return ok(at)


@pytest.mark.parametrize("moment", ["before", "claim", "during", "after"])
def test_a_click_arriving_during_the_save_keeps_the_result_and_saves_once(paths, monkeypatch, moment):
    at = open_form(open_page())
    monkeypatch.setattr(review_later, "SAVE_WAIT_SECONDS", 2)
    start, calls = counts(paths), []
    interrupt(monkeypatch, moment, calls)
    click_defer(at)
    assert calls                                                       # the extra click was really queued
    assert at.success and at.success[0].proto.title == SAVED, body(at.error)
    assert {t: counts(paths)[t] - start[t] for t in start} == ONE_ROW
    assert review_later.OPEN_KEY not in at.session_state and review_later.HELD_KEY not in at.session_state
    assert keys(at) == [review_later.PREFIX + "dismiss"] + deferred_card(2) + card(3) + [PICKER_OPEN]
    at.run()
    assert at.success and at.success[0].proto.title == SAVED and len(rows(paths["workspace"])) == 1
    at.sidebar.radio(key=state.WORKSPACE_KEY).set_value(state.STANDARD).run()
    assert not [key for key in at.session_state if str(key).startswith(state.ACTION_STATE_PREFIX)]


@pytest.mark.parametrize("moment", ["claim", "during", "after"])
def test_a_click_arriving_during_review_now_reopens_once(paths, monkeypatch, moment):
    at = click_defer(open_form(open_page()))
    calls = []
    interrupt(monkeypatch, moment, calls, backend="reopen_review")
    at.button(key=k(2, "reopen")).click().run()
    assert calls
    assert [s.proto.title for s in ok(at).success] == ["Review reopened: M2"], body(at.error)
    assert [r["event"] for r in rows(paths["workspace"])] == ["deferred", "reopened"]
    assert keys(at) == [review_later.PREFIX + "dismiss"] + card(2) + card(3) + [PICKER_OPEN]


@pytest.mark.parametrize("moment", ["claim", "during", "after"])
def test_a_click_arriving_during_a_refused_save_keeps_the_refusal(paths, monkeypatch, moment):
    at = open_form(open_page())
    at.text_area(key=k(2, "reason")).set_value("bell\x07")
    before, calls = dump(paths["workspace"]), []
    interrupt(monkeypatch, moment, calls)
    click_defer(at)
    if moment != "during":                                             # a refused reason never opens the database
        assert calls
    no_success(at)
    assert [e.proto.title for e in at.error] == ["Reason not accepted: nothing was saved"] * 2
    assert dump(paths["workspace"]) == before


def test_an_unexpected_error_is_reported_as_unknown_never_as_saved(paths, monkeypatch):
    at = open_form(open_page())
    monkeypatch.setattr(rl, "defer_review", lambda *a: (_ for _ in ()).throw(RuntimeError("a real bug")))
    at.button(key=k(2, "confirm")).click().run()
    no_success(at)
    result = at.session_state[review_later.OUTCOME_KEY]
    assert result.finished.is_set() and result.outcome.status == review_later.UNKNOWN
    assert "not known" in result.outcome.message and rows(paths["workspace"]) == []


# ---------------- fast reruns: the next run starts while the stopped run is still saving ----------------

def save_in_another_thread(at, monkeypatch, hold_seconds):
    store, memory_id, fingerprint, result = at.session_state[review_later.HELD_KEY]
    entered, release = threading.Event(), threading.Event()
    real_marks, used = rl._marks, []

    def slow_marks(conn):                                               # inside the transaction, under the lock
        used.append(1)
        if len(used) == 1:
            entered.set()
            release.wait(hold_seconds)
        return real_marks(conn)
    monkeypatch.setattr(rl, "_marks", slow_marks)
    assert result.claim()                                              # the click the stopped run took
    saver = threading.Thread(target=review_later._save, args=(
        result, memory_id, True, lambda writer: rl.defer_review(writer, memory_id, fingerprint)))
    saver.start()
    assert entered.wait(20)
    return saver, release, result


def test_a_new_run_waits_for_a_save_still_running_in_the_stopped_run(paths, monkeypatch):
    at = open_form(open_page())
    saver, release, result = save_in_another_thread(at, monkeypatch, hold_seconds=10)
    at.session_state[review_later.OUTCOME_KEY] = result                # as the stopped callback left it
    threading.Timer(1.0, release.set).start()
    at.run()                                                           # the new run
    saver.join(20)
    assert not at.exception, at.exception
    assert at.success and at.success[0].proto.title == SAVED
    assert keys(at) == [review_later.PREFIX + "dismiss"] + deferred_card(2) + card(3) + [PICKER_OPEN]
    assert len(rows(paths["workspace"])) == 1


def test_a_save_outlasting_the_wait_says_so_and_shows_the_result_next_run(paths, monkeypatch):
    at = open_form(open_page())
    monkeypatch.setattr(review_later, "SAVE_WAIT_SECONDS", 0.5)
    saver, release, result = save_in_another_thread(at, monkeypatch, hold_seconds=20)
    at.session_state[review_later.OUTCOME_KEY] = result
    at.run()
    assert not at.exception, at.exception
    assert at.main.info and at.main.info[0].proto.title == "Saving…"
    no_success(at)
    assert k(2, "confirm") not in keys(at) and "is being saved" in " ".join(m.value for m in at.markdown)
    release.set()
    saver.join(20)
    at.run()
    assert at.success and at.success[0].proto.title == SAVED and len(rows(paths["workspace"])) == 1


def test_a_claimed_deferral_cannot_be_saved_again(paths, monkeypatch):
    at = open_form(open_page())
    monkeypatch.setattr(review_later, "SAVE_WAIT_SECONDS", 0.5)
    held = at.session_state[review_later.HELD_KEY]
    assert held[3].claim()                                             # taken by another run (never finishing)
    click_defer(at)
    assert rows(paths["workspace"]) == [] and not at.success
    assert k(2, "confirm") not in keys(at)
    assert [i.proto.title for i in at.main.info] == ["Saving…"]


def test_while_saving_nothing_else_can_open_for_any_memory(paths, monkeypatch):
    at = open_form(open_page())
    monkeypatch.setattr(review_later, "SAVE_WAIT_SECONDS", 0.5)
    saver, release, result = save_in_another_thread(at, monkeypatch, hold_seconds=20)
    at.session_state[review_later.OUTCOME_KEY] = result
    at.run()
    assert not [b for b in keys(at) if b.startswith(k(2, ""))]         # no Defer, Cancel
    at.button(key=k(3, "open")).click().run()                          # another form cannot open meanwhile
    assert at.session_state[review_later.OPEN_KEY] == 2 and "still being saved" in " ".join(
        c.value for c in at.caption)
    assert at.session_state[review_later.HELD_KEY][3] is result
    release.set()
    saver.join(20)
    at.run()
    assert at.success and at.success[0].proto.title == SAVED


def test_switching_workspace_during_a_save_shows_its_result_nowhere_else(paths, monkeypatch):
    before_mine = dump(paths["mine"])
    at = open_form(open_page())
    saver, release, result = save_in_another_thread(at, monkeypatch, hold_seconds=20)
    at.session_state[review_later.OUTCOME_KEY] = result
    at.sidebar.radio(key=state.WORKSPACE_KEY).set_value(state.STANDARD).run()
    release.set()
    saver.join(20)
    at.run()
    no_success(ok(at))                                                  # never on the Standard workspace
    assert not [key for key in at.session_state if str(key).startswith(state.ACTION_STATE_PREFIX)]
    assert result.outcome.ok and len(rows(paths["workspace"])) == 1    # saved on its own store
    assert dump(paths["mine"]) == before_mine
    at.sidebar.radio(key=state.WORKSPACE_KEY).set_value(state.DEPENDENCY).run()
    at.switch_page("app_pages/revalidation.py").run()
    no_success(ok(at))                                                  # the old banner is gone for good
    assert keys(at) == deferred_card(2) + card(3) + [PICKER_OPEN]      # the page shows the saved deferral


def test_two_tabs_deferring_the_same_flags_save_one(paths):
    a, b = open_form(open_page()), open_form(open_page())
    click_defer(a)
    click_defer(b)
    assert a.success and [e.proto.title for e in b.error][0] == "Already marked 'review later': nothing was saved"
    assert len(rows(paths["workspace"])) == 1
