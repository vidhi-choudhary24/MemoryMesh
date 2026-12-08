"""Stage 4D-2: the "Still true" action on the Impact & revalidation page (ui/still_true.py), driven through the
real app with AppTest. Temporary databases only; rules extraction; no network; data/ is never opened.

The Dependency workspace holds the guided scenario after Act 2 (M2 and M3 flagged by Server Orion's change),
plus a known unverified source. My memory and the Demo sandbox hold their own subjects.
"""
import hashlib
import sqlite3

import pytest
import streamlit as st
from streamlit.testing.v1 import AppTest

from memorymesh import config, db, dependency_scenario as scenario, memory, revalidation as rv
from memorymesh.dependency_impact import assess_memories, trace
from memorymesh.memory import ingest
from memorymesh.models import Decision
from ui import components as ui
from ui import it_changed, review_later, state, still_true

APP = config.ROOT / "app.py"
PAGE = "app_pages/revalidation.py"
GOOD = "I checked the current deployment configuration and this version is still in use."


# ---------------- fixtures and helpers ----------------

def note(conn, text, source="SRE Lead", trust="normal", date="2026-03-04"):
    report = ingest(conn, text, source, trust, date, mode="rules")
    assert report.error is None, report.error


@pytest.fixture
def paths(tmp_path, monkeypatch):
    paths = {name: tmp_path / f"{name}.db" for name in ("mine", "sandbox", "workspace")}
    monkeypatch.setattr(config, "DB_PATH", paths["mine"])
    monkeypatch.setattr(config, "DEMO_DB_PATH", paths["sandbox"])
    monkeypatch.setattr(config, "DEPENDENCY_DB_PATH", paths["workspace"])
    monkeypatch.setattr(config, "EXTRACTION_MODE", "rules")
    for name, subject in (("mine", "Server Mine"), ("sandbox", "Server Sandbox")):
        c = db.connect(paths[name])
        note(c, f"{subject} uses Python 3.11 in production.", "Ops Wiki", "verified", "2026-01-04")
        c.close()
    c = db.connect(paths["workspace"])
    check = scenario.Checks(lambda line: None)
    scenario.act1(c, check)
    scenario.act2(c, check)
    assert check.ok
    with c:
        db.get_or_create_source(c, "Rumour Mill", "unverified")
    c.close()
    st.cache_resource.clear()
    yield paths
    st.cache_resource.clear()


def open_page() -> AppTest:
    at = AppTest.from_file(str(APP), default_timeout=60).run()
    at.sidebar.radio(key=state.WORKSPACE_KEY).set_value(state.DEPENDENCY).run()
    at.switch_page(PAGE).run()
    assert not at.exception, at.exception
    return at


def k(memory_id, name):
    return still_true.key(memory_id, name)


def start(at, memory_id=3):
    at.button(key=k(memory_id, "open")).click().run()
    assert not at.exception, at.exception
    return at


def fill(at, memory_id=3, source="Ops Wiki", explanation=GOOD, trust=None):
    at.text_input(key=k(memory_id, "source")).set_value(source)
    at.text_area(key=k(memory_id, "explanation")).set_value(explanation)
    if trust is not None:
        at.segmented_control(key=k(memory_id, "trust")).set_value(trust)
    at.run()
    return at


def check(at, memory_id=3):
    at.button(key=k(memory_id, "check")).click().run()
    assert not at.exception, at.exception
    return at


def confirm(at, memory_id=3):
    at.button(key=k(memory_id, "confirm")).click().run()
    assert not at.exception, at.exception
    return at


def through_check(memory_id=3, **form):
    at = start(open_page(), memory_id)
    return check(fill(at, memory_id, **form), memory_id)


def keys(at) -> list:
    return [b.key for b in at.button]


def card(memory_id) -> list:
    """A flagged memory's card buttons: "Still true…", since Stage 4D-3 "It changed…", and since Stage 4D-4
    "Review later…"."""
    return [k(memory_id, "open"), it_changed.key(it_changed.CARD, memory_id, "open"),
            review_later.key(memory_id, "open")]


PICKER = it_changed.PREFIX + "picker_open"          # Stage 4D-3: "Report a change"


def body(alerts) -> str:
    return " ".join(a.value for a in alerts)


def text(at) -> str:
    return " ".join([m.value for m in at.markdown] + [c.value for c in at.caption])


def dump(path) -> str:
    c = sqlite3.connect(str(path))
    try:
        return "\n".join(c.iterdump())
    finally:
        c.close()


def count(path, sql, *args):
    c = sqlite3.connect(str(path))
    try:
        return c.execute(sql, args).fetchone()[0]
    finally:
        c.close()


def evidence(paths, memory_id=3) -> int:
    return count(paths["workspace"], "SELECT COUNT(*) FROM evidence WHERE memory_id = ?", memory_id)


def no_success(at):
    assert not at.success and "Confirmed:" not in body(at.warning)


def lock_free() -> bool:
    if not state.WRITE_LOCK.acquire(blocking=False):
        return False
    state.WRITE_LOCK.release()
    return True


# ---------------- 1-4, 19: where the action appears ----------------

def test_the_action_appears_only_on_flagged_memories(paths):
    at = open_page()
    assert keys(at) == card(2) + card(3) + [PICKER]               # M2 and M3 are flagged
    for memory_id in (1, 4, 5, 6, 7, 8):                            # historical, unflagged, links
        assert k(memory_id, "open") not in keys(at)
    shown = text(at)
    assert "**Sources:** Ops Wiki (verified)" in shown and "Needs attention" in shown


@pytest.mark.parametrize("memory_id", [1, 4, 5, 8])                # historical, unflagged, a link, unflagged
def test_no_form_opens_for_a_memory_without_a_card(paths, memory_id):
    at = open_page()
    at.session_state[still_true.OPEN_KEY] = memory_id               # as if a request named it
    at.run()
    assert not at.exception
    assert k(memory_id, "source") not in [w.key for w in at.text_input]
    assert k(memory_id, "check") not in keys(at)


def test_the_form_opens_on_its_card_and_cancel_closes_it(paths):
    at = start(open_page())
    assert [w.key for w in at.text_input] == [k(3, "source")]
    assert at.segmented_control(key=k(3, "trust")).value is None   # no trust level chosen for the user
    assert k(2, "open") in keys(at) and k(3, "open") not in keys(at)
    at.button(key=k(3, "cancel")).click().run()
    assert keys(at) == card(2) + card(3) + [PICKER] and not at.text_input


# ---------------- 5-8: explanation and source ----------------

@pytest.mark.parametrize("explanation, words", [("", "Explain how"), ("   ", "Explain how"),
                                                 ("I think this is still correct.", "uncertain"),
                                                 ("This is no longer true.", "negation")])
def test_explanations_that_do_not_confirm_are_refused(paths, explanation, words):
    before = dump(paths["workspace"])
    at = through_check(explanation=explanation)
    assert words in body(at.error) and "nothing was saved" in at.error[0].proto.title.lower()
    assert k(3, "confirm") not in keys(at) and not at.main.info and dump(paths["workspace"]) == before
    assert at.text_area(key=k(3, "explanation")).value == explanation        # the user's text is left as typed


def test_an_existing_unverified_source_is_refused_and_stays_unverified(paths):
    before = dump(paths["workspace"])
    at = through_check(source="Rumour Mill", trust="verified")
    assert "unverified source" in body(at.error) and k(3, "confirm") not in keys(at)
    assert "already knows, trusted as **unverified**" in text(at)
    assert dump(paths["workspace"]) == before


def test_a_new_source_needs_an_explicit_trust_level(paths):
    before = dump(paths["workspace"])
    at = through_check(source="Infra Audit")
    assert "choose its trust level" in body(at.error) and k(3, "confirm") not in keys(at)
    assert dump(paths["workspace"]) == before
    at.segmented_control(key=k(3, "trust")).set_value("normal").run()
    check(at)
    assert "Infra Audit (normal) · a new source" in body(at.main.info)
    confirm(at)
    assert at.success and "Infra Audit (normal)" in body(at.success)
    assert count(paths["workspace"], "SELECT trust_level FROM sources WHERE name = 'Infra Audit'") == "normal"


def test_an_existing_source_keeps_its_stored_trust(paths):
    at = through_check(source="SRE Lead", trust="verified")
    assert "SRE Lead (normal)" in body(at.main.info) and "a new source" not in body(at.main.info)
    assert "already knows, trusted as **normal**. That level is kept." in text(at)
    confirm(at)
    assert "SRE Lead (normal)" in body(at.success)
    assert count(paths["workspace"], "SELECT trust_level FROM sources WHERE name = 'SRE Lead'") == "normal"


def test_a_checked_confirmation_locks_the_form_until_edit(paths):
    at = through_check()
    assert at.text_input(key=k(3, "source")).disabled and at.text_area(key=k(3, "explanation")).disabled
    assert "Ready to confirm" == at.main.info[0].proto.title and k(3, "confirm") in keys(at)
    at.button(key=k(3, "edit")).click().run()
    assert not at.text_input(key=k(3, "source")).disabled and k(3, "confirm") not in keys(at)
    assert at.text_input(key=k(3, "source")).value == "Ops Wiki"              # the inputs are kept


# ---------------- 9-12: success, refreshed trace, honest results ----------------

def test_a_confirmation_is_saved_and_the_page_shows_the_fresh_trace(paths, monkeypatch):
    calls = []
    real = state.write_connection

    def spy(store):
        calls.append(store)
        return real(store)
    monkeypatch.setattr(state, "write_connection", spy)
    start_evidence = evidence(paths)
    at = through_check()
    assert calls == [] and evidence(paths) == start_evidence          # checking writes nothing
    confirm(at)
    assert calls == [state.DEPENDENCY_WORKSPACE] and evidence(paths) == start_evidence + 1 and lock_free()
    banner = body(at.success)
    assert at.success[0].proto.title == "Confirmed: M3 is still true"
    label = assess_memories(state.get_conn(str(paths["workspace"])), [3])[3].label
    for part in ("**App Ledger** · Python version (production): **3.11** · M3", "Ops Wiki (verified)", GOOD,
                 "MODIFY/reinforce", ui.support_badge(label), "a fresh dependency trace confirms M3 no longer needs"):
        assert part in banner, part
    assert label != "needs_attention"
    assert not at.error and not at.warning
    # the page itself, from a fresh trace: M3 moved from "Needs revalidation" to "Already revalidated"
    assert {m.label: m.value for m in at.metric} == {"Need revalidation": "1", "Changes responsible": "1",
                                                      "Impact paths": "1", "Already revalidated": "1"}
    assert keys(at) == [still_true.PREFIX + "dismiss"] + card(2) + [PICKER]
    assert "Confirmed again by **Ops Wiki** (verified)" in text(at)
    assert sorted({i.memory_id for i in trace(state.get_conn(str(paths["workspace"]))).impacts}) == [2]
    at.button(key=still_true.PREFIX + "dismiss").click().run()
    assert not at.success and keys(at) == card(2) + [PICKER]


def test_a_memory_still_flagged_after_the_save_is_shown_honestly(paths, monkeypatch):
    at = through_check()
    before_save = trace(state.get_conn(str(paths["workspace"])))
    saved = []
    real_commit, real_trace = rv.commit, rv.trace
    monkeypatch.setattr(rv, "commit", lambda conn, result: saved.append(1) or real_commit(conn, result))
    monkeypatch.setattr(rv, "trace", lambda conn: before_save if saved else real_trace(conn))
    confirm(at)
    no_success(at)
    assert at.warning and at.warning[0].proto.title == "Saved, but M3 still needs revalidation"
    reasons = [i.reason for i in before_save.impacts if i.memory_id == 3]
    assert reasons and all(ui.plain(r) in body(at.warning) for r in reasons)
    assert evidence(paths) == 2                                         # it was saved, and says so


# ---------------- 13-16: stale, unexpected, failure, duplicates ----------------

def test_a_change_after_the_check_is_refused_as_stale(paths):
    at = through_check()
    c = db.connect(paths["workspace"])
    note(c, "App Atlas uses Python 3.11 in staging.")
    c.close()
    before = dump(paths["workspace"])
    confirm(at)
    no_success(at)
    assert at.error[0].proto.title == "Memory changed since the check: nothing was saved"
    assert dump(paths["workspace"]) == before and lock_free()


def test_an_unexpected_decision_is_never_shown_as_success(paths, monkeypatch):
    at = through_check()
    before = dump(paths["workspace"])
    real, calls = memory.decide, []

    def decide(*args, **kwargs):                                      # the save decides otherwise
        calls.append(1)
        return real(*args, **kwargs) if len(calls) == 1 else Decision("REVIEW", "conflict", 3, "forced")
    monkeypatch.setattr(memory, "decide", decide)
    confirm(at)
    no_success(at)
    assert at.error[0].proto.title == "Not confirmed: nothing was saved" and "rolled back" in body(at.error)
    assert dump(paths["workspace"]) == before and lock_free()


def test_a_database_failure_is_never_shown_as_success(paths, monkeypatch):
    at = through_check()
    before = dump(paths["workspace"])
    real_commit = rv.commit

    def broken(*args, **kwargs):
        raise sqlite3.OperationalError("disk I/O error")

    def failing(conn, result):
        monkeypatch.setattr(memory, "_history", broken)
        return real_commit(conn, result)
    monkeypatch.setattr(rv, "commit", failing)
    confirm(at)
    no_success(at)
    assert at.error[0].proto.title == "Database error: nothing was saved" and "disk I/O error" in body(at.error)
    assert dump(paths["workspace"]) == before and lock_free()


def test_after_a_confirmation_the_same_request_has_nothing_to_click(paths):
    at = through_check()
    held = at.session_state[still_true.HELD_KEY]
    confirm(at)
    assert at.success and evidence(paths) == 2
    at.session_state[still_true.HELD_KEY] = held                      # the same request, replayed
    at.session_state[still_true.OPEN_KEY] = 3
    at.run()
    assert k(3, "confirm") not in keys(at) and k(3, "open") not in keys(at)   # M3 has no card any more
    assert evidence(paths) == 2


def double_click():                      # AppTest script: the confirm callback delivered twice in one session
    from ui import still_true
    still_true._confirm()
    still_true._confirm()


def test_a_double_click_saves_once(paths):
    at = through_check()
    held = at.session_state[still_true.HELD_KEY]
    clicks = AppTest.from_function(double_click, default_timeout=60)
    clicks.session_state[state.WORKSPACE_KEY] = state.DEPENDENCY
    clicks.session_state[still_true.HELD_KEY] = held
    clicks.run()
    assert not clicks.exception, clicks.exception
    outcome = clicks.session_state[still_true.OUTCOME_KEY].outcome
    assert outcome.ok and outcome.saved and evidence(paths) == 2   # the second call found nothing to save
    assert still_true.HELD_KEY not in clicks.session_state


def test_two_tabs_confirming_the_same_memory_save_once(paths):
    first, second = through_check(source="Ops Wiki"), through_check(source="SRE Lead")
    confirm(first)
    confirm(second)
    assert first.success and evidence(paths) == 2
    no_success(second)
    assert second.error[0].proto.title == "Memory changed since the check: nothing was saved"
    assert evidence(paths) == 2 and lock_free()


# ---------------- 17-18: workspaces ----------------

def test_the_standard_workspace_has_no_still_true_controls(paths):
    at = AppTest.from_file(str(APP), default_timeout=60).run()
    for store in (state.MY_MEMORY, state.DEMO_SANDBOX):
        at.sidebar.radio(key=state.STORE_KEY).set_value(store).run()
        assert not at.exception
        assert not [b for b in keys(at) if b and b.startswith(still_true.PREFIX)]
        with pytest.raises(ValueError, match="Could not find a navigation page"):
            at.switch_page(PAGE)


def test_switching_workspace_clears_the_confirmation_state(paths):
    before = {n: hashlib.sha256(p.read_bytes()).hexdigest() for n, p in paths.items()}
    at = through_check()
    assert at.session_state[still_true.HELD_KEY]
    at.sidebar.radio(key=state.WORKSPACE_KEY).set_value(state.STANDARD).run()
    assert not at.exception
    assert not [key for key in at.session_state if str(key).startswith(state.ACTION_STATE_PREFIX)]
    at.sidebar.radio(key=state.WORKSPACE_KEY).set_value(state.DEPENDENCY).run()
    at.switch_page(PAGE).run()
    assert keys(at) == card(2) + card(3) + [PICKER] and not at.main.info and not at.text_input
    st.cache_resource.clear()
    assert {n: hashlib.sha256(p.read_bytes()).hexdigest() for n, p in paths.items()} == before


def test_a_confirmation_writes_only_the_dependency_workspace(paths):
    before = {n: hashlib.sha256(p.read_bytes()).hexdigest() for n, p in paths.items()}
    confirm(through_check())
    st.cache_resource.clear()
    after = {n: hashlib.sha256(p.read_bytes()).hexdigest() for n, p in paths.items()}
    assert after["mine"] == before["mine"] and after["sandbox"] == before["sandbox"]
    assert after["workspace"] != before["workspace"]


# ---------------- a rerun arriving while a confirmation is being saved (real browser: rapid clicks) ----------------
#
# In the browser, every click on "Confirm still true" that arrives while the save runs queues a rerun request.
# Streamlit raises it at the next st.session_state access, even inside an on_click callback, and abandons the
# rest of that callback. These tests queue the same request at the same moments with Streamlit's own API, so the
# interruption happens exactly as it does in the browser.

def queue_another_click():
    """What a further click on the same button does while the callback runs: a rerun request carrying the
    interaction's widget states (the Confirm trigger included) is queued for this session."""
    from streamlit.runtime.scriptrunner_utils.script_requests import RerunData
    from streamlit.runtime.scriptrunner_utils.script_run_context import get_script_run_ctx
    ctx = get_script_run_ctx()
    clicked = ctx.session_state._state._current_interaction_widget_states
    assert clicked is not None                                          # we are inside a callback
    assert ctx.script_requests.request_rerun(RerunData(query_string=ctx.query_string, widget_states=clicked,
                                                       page_script_hash=ctx.page_script_hash))


def interrupt(monkeypatch, moment, calls):
    """Queue another click at `moment`: 'before' (while the callback reads the held confirmation), 'claim' (the
    moment it is claimed), 'during' (inside the write lock, while the save runs) or 'after' (the save has just
    returned)."""
    if moment == "claim":
        real_claim = still_true._Result.claim

        def claim(self):
            if not calls:
                calls.append("claim")
                queue_another_click()
            return real_claim(self)
        monkeypatch.setattr(still_true._Result, "claim", claim)
    elif moment == "before":
        real_store = still_true._store

        def store():
            if not calls:
                calls.append("before")
                queue_another_click()
            return real_store()
        monkeypatch.setattr(still_true, "_store", store)
    elif moment == "during":
        real_writer = state.write_connection

        def writer(store):
            calls.append("during")
            if calls.count("during") == 1:
                queue_another_click()
            return real_writer(store)
        monkeypatch.setattr(state, "write_connection", writer)
    else:
        real_commit = rv.commit_still_true

        def commit(open_writer, prepared):
            outcome = real_commit(open_writer, prepared)
            calls.append("after")
            if calls.count("after") == 1:
                queue_another_click()
            return outcome
        monkeypatch.setattr(rv, "commit_still_true", commit)


def rows(paths) -> dict:
    return {t: count(paths["workspace"], f"SELECT COUNT(*) FROM {t}")
            for t in ("observations", "evidence", "decisions", "memory_history", "memories", "sources")}


@pytest.mark.parametrize("moment", ["before", "claim", "during", "after"])
def test_a_click_arriving_during_the_save_keeps_the_result(paths, monkeypatch, moment):
    at = through_check()
    monkeypatch.setattr(still_true, "SAVE_WAIT_SECONDS", 2)           # a lost save shows "Saving…" quickly
    start_rows, calls = rows(paths), []
    interrupt(monkeypatch, moment, calls)
    confirm(at)
    assert calls                                                       # the extra click was really queued
    assert at.success and at.success[0].proto.title == "Confirmed: M3 is still true", body(at.error)
    assert "Ops Wiki (verified)" in body(at.success) and GOOD in body(at.success)
    added = {t: rows(paths)[t] - start_rows[t] for t in start_rows}
    assert added == {"observations": 1, "evidence": 1, "decisions": 1, "memory_history": 1, "memories": 0,
                     "sources": 0}                                     # saved exactly once
    assert still_true.OPEN_KEY not in at.session_state and still_true.HELD_KEY not in at.session_state
    assert not at.text_input and not at.main.info and keys(at) == [still_true.PREFIX + "dismiss"] + card(2) + [PICKER]
    assert lock_free()
    at.run()                                                           # a later rerun still shows it
    assert at.success and at.success[0].proto.title == "Confirmed: M3 is still true"
    at.sidebar.radio(key=state.WORKSPACE_KEY).set_value(state.STANDARD).run()
    assert not [key for key in at.session_state if str(key).startswith(state.ACTION_STATE_PREFIX)]


@pytest.mark.parametrize("moment", ["claim", "during", "after"])
def test_a_click_arriving_during_a_refused_save_keeps_the_refusal(paths, monkeypatch, moment):
    at = through_check()
    c = db.connect(paths["workspace"])
    note(c, "App Atlas uses Python 3.11 in staging.")                  # makes the checked confirmation stale
    c.close()
    before, calls = dump(paths["workspace"]), []
    interrupt(monkeypatch, moment, calls)
    confirm(at)
    assert calls
    no_success(at)
    titles = [e.proto.title for e in at.error]
    assert titles == ["Memory changed since the check: nothing was saved"] * 2, titles   # banner, and the form
    assert dump(paths["workspace"]) == before and lock_free()
    assert k(3, "confirm") not in keys(at)                             # nothing left to save
    assert not at.text_input(key=k(3, "source")).disabled               # the form stays open, unlocked


@pytest.mark.parametrize("moment", ["during", "after"])
def test_a_click_arriving_during_a_failed_save_keeps_the_failure(paths, monkeypatch, moment):
    at = through_check()
    before, calls = dump(paths["workspace"]), []
    real_commit = rv.commit

    def broken(*args, **kwargs):
        raise sqlite3.OperationalError("disk I/O error")

    def failing(conn, result):
        monkeypatch.setattr(memory, "_history", broken)
        return real_commit(conn, result)
    monkeypatch.setattr(rv, "commit", failing)
    interrupt(monkeypatch, moment, calls)
    confirm(at)
    assert calls
    no_success(at)
    assert at.error and at.error[0].proto.title == "Database error: nothing was saved"
    assert dump(paths["workspace"]) == before and lock_free()


# ---------------- fast reruns: the next run starts while the stopped run is still saving ----------------
#
# With fast reruns (Streamlit's default), a further click starts the next run at once in a new thread; the
# stopped run's thread carries on with the save. Here that thread is played by still_true._save (exactly what
# _confirm does after its claim), slowed inside the save; the page run (at.run()) is the new run.

def save_in_another_thread(at, monkeypatch, hold_seconds):
    import threading
    store, memory_id, prepared, result = at.session_state[still_true.HELD_KEY]
    entered, release = threading.Event(), threading.Event()
    real_commit = rv.commit

    def slow_commit(conn, prepared_result):
        entered.set()
        release.wait(hold_seconds)
        return real_commit(conn, prepared_result)
    monkeypatch.setattr(rv, "commit", slow_commit)
    assert result.claim()                                              # the click the stopped run took
    saver = threading.Thread(target=still_true._save, args=(result, store, memory_id, prepared, True))
    saver.start()
    assert entered.wait(10)                                            # the save is running, inside the lock
    return saver, release, result


def test_a_new_run_waits_for_a_save_still_running_in_the_stopped_run(paths, monkeypatch):
    import threading
    at = through_check()
    start_rows = rows(paths)
    saver, release, result = save_in_another_thread(at, monkeypatch, hold_seconds=10)
    threading.Timer(1.0, release.set).start()                          # finishes while the new run waits
    at.run()                                                           # the new run
    saver.join(10)
    assert not at.exception, at.exception
    assert at.success and at.success[0].proto.title == "Confirmed: M3 is still true"
    assert {m.label: m.value for m in at.metric} == {"Need revalidation": "1", "Changes responsible": "1",
                                                      "Impact paths": "1", "Already revalidated": "1"}
    added = {t: rows(paths)[t] - start_rows[t] for t in start_rows}
    assert added == {"observations": 1, "evidence": 1, "decisions": 1, "memory_history": 1, "memories": 0,
                     "sources": 0}
    assert still_true.HELD_KEY not in at.session_state and still_true.OPEN_KEY not in at.session_state
    assert not at.text_input and keys(at) == [still_true.PREFIX + "dismiss"] + card(2) + [PICKER] and lock_free()


def test_a_save_outlasting_the_wait_says_so_and_shows_the_result_next_run(paths, monkeypatch):
    at = through_check()
    monkeypatch.setattr(still_true, "SAVE_WAIT_SECONDS", 0.5)
    saver, release, result = save_in_another_thread(at, monkeypatch, hold_seconds=10)
    at.run()                                                           # the new run gives up waiting
    assert not at.exception, at.exception
    assert at.main.info and at.main.info[0].proto.title == "Saving…"
    no_success(at)
    assert not at.error and evidence(paths) == 1                       # nothing claimed as saved yet
    assert k(3, "confirm") not in keys(at)                             # the claimed one cannot be clicked again
    release.set()
    saver.join(10)
    at.run()
    assert at.success and at.success[0].proto.title == "Confirmed: M3 is still true" and evidence(paths) == 2
    assert not at.text_input and lock_free()


def test_a_claimed_confirmation_cannot_be_saved_again(paths, monkeypatch):
    at = through_check()
    monkeypatch.setattr(still_true, "SAVE_WAIT_SECONDS", 0.5)
    held = at.session_state[still_true.HELD_KEY]
    assert held[3].claim()                                             # taken by another run (never finishing)
    confirm(at)
    assert evidence(paths) == 1 and not at.success and lock_free()     # this click found it taken
    assert k(3, "confirm") not in keys(at)                             # nothing offered to confirm again
    assert [i.proto.title for i in at.main.info] == ["Saving…"]        # not "Ready to confirm"
