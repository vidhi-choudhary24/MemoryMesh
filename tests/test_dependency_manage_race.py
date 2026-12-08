"""Stage 4E: editing and removing dependency links under stale previews, concurrent saves, failures and rapid
clicks. Temporary databases only; rules extraction; no network.

Backend: every save is all or nothing, exactly once; a preview made on another state of memory is refused; a
failure at any point inside the transaction leaves the database byte-for-byte as it was.
UI: the Stage 4D-2 / 4D-3 / 4D-4 rapid-click pattern (ui/manage_links.py), tested the same way: a further click is
queued with Streamlit's own API at each moment of the save.
"""
import dataclasses
import sqlite3
import threading

import pytest

from memorymesh import config, db, dependency_manage as dm
from memorymesh.memory import ingest
from ui import manage_links, state

from test_dependency_manage import (SOURCE, WHY, build, counts, dump, flagged, no_ai, row,  # noqa: F401
                                    writer_for)
from test_it_changed_race import queue_another_click
from test_manage_dependencies_ui import ck, confirm, fk, keys, paths, through_check  # noqa: F401
from test_it_changed_ui import body, no_success

REMOVED = {"observations": 1, "memories": 0, "evidence": 0, "decisions": 1, "memory_history": 2, "sources": 0,
           "entities": 0}


@pytest.fixture
def ws(tmp_path):
    path = tmp_path / "workspace.db"
    c = build(path)
    yield path, c
    c.close()


def delta(before, c) -> dict:
    after = counts(c)
    return {t: after[t] - before[t] for t in before}


# ---------------- stale previews ----------------

def test_a_preview_made_before_another_save_is_refused(ws):
    path, c = ws
    plan = dm.prepare_removal(c, 5, SOURCE, WHY)
    ingest(c, "Server Orion runs Ubuntu 24.04.", SOURCE, "verified", "2026-05-01", mode="demo",
           demo_claims=[{"entity": "Server Orion", "attribute": "os_version", "value": "Ubuntu 24.04"}])
    before = dump(c)
    out = dm.commit_change(writer_for(path), plan)
    assert out.status == dm.STALE and not out.saved and "Nothing was saved" in out.message
    assert dump(c) == before and row(c, 5)["status"] == "active"


def test_a_plan_is_saved_exactly_once(ws):
    path, c = ws
    plan = dm.prepare_removal(c, 5, SOURCE, WHY)
    before = counts(c)
    assert dm.commit_change(writer_for(path), plan).ok
    again = dm.commit_change(writer_for(path), plan)
    assert again.status == dm.STALE and not again.saved and delta(before, c) == REMOVED


def test_an_edit_and_a_removal_of_the_same_link_save_only_the_first(ws):
    path, c = ws
    removal = dm.prepare_removal(c, 5, SOURCE, WHY)
    edit = dm.prepare_edit(c, 5, "App Atlas", None, None, SOURCE, WHY)
    assert dm.commit_change(writer_for(path), edit).ok
    before = dump(c)
    out = dm.commit_change(writer_for(path), removal)
    assert out.status == dm.STALE and dump(c) == before


@pytest.mark.parametrize("field, value", [("explanation", "Another reason was given here."), ("link_id", 6),
                                          ("source", "Someone Else"), ("text", "Changed words."),
                                          ("claim", {"entity": "App Nimbus"}), ("state_token", "0" * 64)])
def test_a_plan_altered_after_its_check_is_refused(ws, field, value):
    path, c = ws
    plan = dataclasses.replace(dm.prepare_removal(c, 5, SOURCE, WHY), **{field: value})
    before = dump(c)
    out = dm.commit_change(writer_for(path), plan)
    assert out.status == dm.STALE and "altered" in out.message and dump(c) == before


def test_something_that_is_not_a_plan_is_refused(ws):
    path, c = ws
    for thing in (None, "plan", object()):
        out = dm.commit_change(writer_for(path), thing)
        assert out.status == dm.STALE and not out.saved


def test_a_change_to_what_would_be_flagged_is_refused_even_with_the_same_memory(ws, monkeypatch):
    """The forecast is made again at the save; if what it marks differs from what was shown, nothing is saved."""
    path, c = ws
    plan = dm.prepare_removal(c, 7, SOURCE, WHY)                      # M2 and M3 stay flagged after it
    real = dm.flag_state
    monkeypatch.setattr(dm, "flag_state", lambda result: real(result)[:1])
    before = dump(c)
    out = dm.commit_change(writer_for(path), plan)
    assert out.status == dm.STALE and "no longer what was shown" in out.message and dump(c) == before


# ---------------- failures inside the transaction: all or nothing ----------------

def test_a_writer_with_an_unfinished_transaction_is_never_used(ws):
    path, c = ws
    plan = dm.prepare_removal(c, 5, SOURCE, WHY)
    w = db.connect(path)
    w.execute("BEGIN")

    class Open:
        def __enter__(self):
            return w

        def __exit__(self, *exc):
            return False
    out = dm.commit_change(lambda: Open(), plan)
    w.rollback()
    w.close()
    assert out.status == dm.FAILED and "unfinished transaction" in out.message and row(c, 5)["status"] == "active"


@pytest.mark.parametrize("kind", [dm.REMOVE, dm.EDIT])
def test_a_database_error_after_the_link_was_closed_rolls_everything_back(ws, monkeypatch, kind):
    path, c = ws
    plan = (dm.prepare_removal(c, 5, SOURCE, WHY) if kind == dm.REMOVE
            else dm.prepare_edit(c, 5, "App Atlas", None, None, SOURCE, WHY))
    real, calls = dm._record_end, []

    def failing(*args, **kwargs):
        calls.append(1)
        if len(calls) > 1:                         # the first call is the forecast's, on the disposable copy
            raise sqlite3.OperationalError("disk I/O error")
        return real(*args, **kwargs)
    monkeypatch.setattr(dm, "_record_end", failing)
    before = dump(c)
    out = dm.commit_change(writer_for(path), plan)
    assert out.status == dm.FAILED and "rolled back" in out.message and not out.saved
    assert dump(c) == before and flagged(c) == [2, 3]


def test_rows_other_than_expected_roll_everything_back(ws, monkeypatch):
    path, c = ws
    plan = dm.prepare_edit(c, 5, "App Atlas", None, None, SOURCE, WHY)
    monkeypatch.setattr(dm, "_expected_delta", lambda kind: {t: 0 for t in dm.TABLES})
    before = dump(c)
    out = dm.commit_change(writer_for(path), plan)
    assert out.status == dm.FAILED and "not written as expected" in out.message and dump(c) == before


def test_a_failure_while_measuring_the_result_rolls_back(ws, monkeypatch):
    path, c = ws
    plan = dm.prepare_removal(c, 5, SOURCE, WHY)
    real, calls = dm.trace, []

    def failing(conn):
        calls.append(1)
        if len(calls) == 4:                        # the forecast at the save (x2), then before and after inside it
            raise sqlite3.OperationalError("database disk image is malformed")
        return real(conn)
    monkeypatch.setattr(dm, "trace", failing)
    before = dump(c)
    out = dm.commit_change(writer_for(path), plan)
    assert len(calls) == 4 and out.status == dm.FAILED and dump(c) == before


# ---------------- concurrent saves ----------------

def run_together(calls) -> list:
    results, start = [None] * len(calls), threading.Barrier(len(calls))

    def go(i, call):
        start.wait()
        results[i] = call()
    threads = [threading.Thread(target=go, args=(i, call)) for i, call in enumerate(calls)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(60)
    return results


def app_writer(path, monkeypatch):
    monkeypatch.setattr(config, "DEPENDENCY_DB_PATH", path)
    return lambda: state.write_connection(state.DEPENDENCY_WORKSPACE)


def test_eight_saves_of_one_removal_at_once_save_it_once(ws, monkeypatch):
    path, c = ws
    plan = dm.prepare_removal(c, 5, SOURCE, WHY)
    before = counts(c)
    results = run_together([lambda: dm.commit_change(app_writer(path, monkeypatch), plan)] * 8)
    assert sum(r.ok for r in results) == 1 and {r.status for r in results if not r.ok} == {dm.STALE}
    assert delta(before, c) == REMOVED


def test_concurrent_saves_without_the_app_lock_still_save_once(ws):
    path, c = ws
    plan = dm.prepare_removal(c, 5, SOURCE, WHY)
    before = counts(c)
    results = run_together([lambda: dm.commit_change(writer_for(path), plan)] * 4)
    assert sum(r.ok for r in results) == 1 and not any(r.saved for r in results if not r.ok)
    assert delta(before, c) == REMOVED


def test_an_edit_and_a_removal_saved_at_once_save_one(ws, monkeypatch):
    path, c = ws
    removal = dm.prepare_removal(c, 5, SOURCE, WHY)
    edit = dm.prepare_edit(c, 5, "App Atlas", None, None, SOURCE, WHY)
    writer = app_writer(path, monkeypatch)
    results = run_together([lambda: dm.commit_change(writer, removal), lambda: dm.commit_change(writer, edit)])
    assert sum(r.ok for r in results) == 1
    links = c.execute("SELECT COUNT(*) FROM memories WHERE entity_id = 2 AND attribute LIKE 'depends_on%' AND "
                      "status = 'active'").fetchone()[0]
    assert links == (1 if results[1].ok else 0)


def test_removing_two_different_links_at_once_needs_a_fresh_check_for_the_second(ws, monkeypatch):
    path, c = ws
    a, b = dm.prepare_removal(c, 5, SOURCE, WHY), dm.prepare_removal(c, 7, SOURCE, WHY)
    writer = app_writer(path, monkeypatch)
    results = run_together([lambda: dm.commit_change(writer, a), lambda: dm.commit_change(writer, b)])
    assert sorted(r.status for r in results) == sorted([dm.REMOVED, dm.STALE])
    stale = a if results[0].status == dm.STALE else b
    again = dm.prepare_removal(c, stale.link_id, SOURCE, WHY)
    assert dm.commit_change(writer, again).ok and flagged(c) == []


# ---------------- the page under rapid clicks ----------------

def interrupt(monkeypatch, moment, calls):
    if moment == "claim":
        real_claim = manage_links._Result.claim

        def claim(self):
            if not calls:
                calls.append("claim")
                queue_another_click()
            return real_claim(self)
        monkeypatch.setattr(manage_links._Result, "claim", claim)
    elif moment == "before":
        real_store = manage_links._store

        def store():
            if not calls:
                calls.append("before")
                queue_another_click()
            return real_store()
        monkeypatch.setattr(manage_links, "_store", store)
    elif moment == "during":
        real_writer = state.write_connection

        def writer(store):
            calls.append("during")
            if calls.count("during") == 1:
                queue_another_click()
            return real_writer(store)
        monkeypatch.setattr(state, "write_connection", writer)
    else:
        real = dm.commit_change

        def wrapped(*args, **kwargs):
            try:
                return real(*args, **kwargs)
            finally:
                calls.append("after")
                if calls.count("after") == 1:
                    queue_another_click()
        monkeypatch.setattr(dm, "commit_change", wrapped)


def ui_counts(paths) -> dict:
    c = db.connect(paths["workspace"])
    try:
        return counts(c)
    finally:
        c.close()


@pytest.mark.parametrize("moment", ["before", "claim", "during", "after"])
def test_a_click_arriving_during_the_save_keeps_the_result_and_saves_once(paths, monkeypatch, moment):
    at = through_check(dm.REMOVE)
    monkeypatch.setattr(manage_links, "SAVE_WAIT_SECONDS", 2)
    start, calls = ui_counts(paths), []
    interrupt(monkeypatch, moment, calls)
    confirm(at, dm.REMOVE)
    assert calls
    assert at.success and at.success[0].proto.title == "Link removed: M5", body(at.error)
    after = ui_counts(paths)
    assert {t: after[t] - start[t] for t in start} == REMOVED
    assert manage_links.OPEN_KEY not in at.session_state and manage_links.HELD_KEY not in at.session_state
    assert keys(at) == [manage_links.PREFIX + "dismiss", ck(7, "edit"), ck(7, "remove"), ck(6, "edit"),
                        ck(6, "remove")]
    at.run()
    assert at.success and at.success[0].proto.title == "Link removed: M5" and ui_counts(paths) == after
    at.sidebar.radio(key=state.WORKSPACE_KEY).set_value(state.STANDARD).run()
    assert not [k for k in at.session_state if str(k).startswith(state.ACTION_STATE_PREFIX)]


def test_an_unexpected_error_is_reported_as_unknown_never_as_saved(paths, monkeypatch):
    at = through_check(dm.REMOVE)
    monkeypatch.setattr(dm, "commit_change", lambda *a: (_ for _ in ()).throw(RuntimeError("a real bug")))
    at.button(key=fk(dm.REMOVE, 5, "confirm")).click().run()
    no_success(at)
    result = at.session_state[manage_links.OUTCOME_KEY]
    assert result.finished.is_set() and result.outcome.status == manage_links.UNKNOWN
    assert "not known" in result.outcome.message


def test_a_claimed_change_cannot_be_saved_again(paths, monkeypatch):
    at = through_check(dm.REMOVE)
    monkeypatch.setattr(manage_links, "SAVE_WAIT_SECONDS", 0.5)
    start = ui_counts(paths)
    held = at.session_state[manage_links.HELD_KEY]
    assert held[4].claim()                                             # taken by another run (never finishing)
    confirm(at, dm.REMOVE)
    assert ui_counts(paths) == start and not at.success
    assert fk(dm.REMOVE, 5, "confirm") not in keys(at)
    assert [i.proto.title for i in at.main.info][:1] == ["Saving…"]


def test_while_saving_no_other_form_opens(paths, monkeypatch):
    at = through_check(dm.REMOVE)
    held = at.session_state[manage_links.HELD_KEY]
    assert held[4].claim()
    manage_links_open = ck(6, "edit")
    at.button(key=manage_links_open).click().run()
    assert at.session_state[manage_links.OPEN_KEY] == (dm.REMOVE, 5)
    assert "still being saved" in " ".join(c.value for c in at.caption)


def test_a_new_run_waits_for_a_save_still_running_in_the_stopped_run(paths, monkeypatch):
    at = through_check(dm.REMOVE)
    store, kind, link_id, plan, result = at.session_state[manage_links.HELD_KEY]
    entered, release = threading.Event(), threading.Event()
    real_verify = dm._verify

    def slow_verify(*args):                                            # inside the transaction, under the lock
        entered.set()
        release.wait(10)
        return real_verify(*args)
    monkeypatch.setattr(dm, "_verify", slow_verify)
    assert result.claim()
    saver = threading.Thread(target=manage_links._save, args=(result, plan, True))
    saver.start()
    assert entered.wait(20)
    threading.Timer(1.0, release.set).start()
    at.run()
    saver.join(20)
    assert not at.exception, at.exception
    assert at.success and at.success[0].proto.title == "Link removed: M5"
    assert keys(at)[0] == manage_links.PREFIX + "dismiss" and ck(5, "edit") not in keys(at)


def test_two_tabs_removing_the_same_link_save_one(paths):
    a, b = through_check(dm.REMOVE), through_check(dm.REMOVE)
    start = ui_counts(paths)
    confirm(a, dm.REMOVE)
    confirm(b, dm.REMOVE)
    assert a.success and [e.proto.title for e in b.error][0] == manage_links.STATUS_TITLES[dm.STALE]
    after = ui_counts(paths)
    assert {t: after[t] - start[t] for t in start} == REMOVED


def test_a_change_checked_in_one_workspace_is_never_saved_in_another(paths, monkeypatch):
    at = through_check(dm.REMOVE)
    store, kind, link_id, plan, result = at.session_state[manage_links.HELD_KEY]
    monkeypatch.setattr(manage_links, "_store", lambda: state.MY_MEMORY)
    before = ui_counts(paths)
    manage_links._save(result, plan, same_store=False)
    assert result.outcome.status == dm.STALE and ui_counts(paths) == before


# ---------------- checks made again inside the transaction ----------------

def test_a_save_landing_between_the_last_check_and_the_transaction_is_refused(ws, monkeypatch):
    """Another writer saves after the checks made outside the transaction and before BEGIN IMMEDIATE."""
    path, c = ws
    plan = dm.prepare_removal(c, 5, SOURCE, WHY)
    real = dm._current

    def then_another_save(conn, plan, now):
        fresh = real(conn, plan, now)
        other = db.connect(path)
        ingest(other, "Server Orion runs Ubuntu 24.04.", SOURCE, "verified", "2026-05-01", mode="demo",
               demo_claims=[{"entity": "Server Orion", "attribute": "os_version", "value": "Ubuntu 24.04"}])
        other.close()
        return fresh
    monkeypatch.setattr(dm, "_current", then_another_save)
    out = dm.commit_change(writer_for(path), plan)
    assert out.status == dm.STALE and "while this was being saved" in out.message and not out.saved
    assert row(c, 5)["status"] == "active" and flagged(c) == [2, 3]


def test_flags_measured_inside_the_transaction_must_be_the_forecast(ws, monkeypatch):
    path, c = ws
    plan = dm.prepare_removal(c, 7, SOURCE, WHY)
    real, calls = dm.flag_state, []

    def differs_inside(result):
        calls.append(1)
        state = real(result)
        return state[:1] if len(calls) == 4 else state    # 1-2: the forecast at the save; 3-4: inside the transaction
    monkeypatch.setattr(dm, "flag_state", differs_inside)
    before = dump(c)
    out = dm.commit_change(writer_for(path), plan)
    assert len(calls) == 4 and out.status == dm.STALE and "rolled back" in out.message
    assert dump(c) == before


def test_a_new_link_stored_unlike_its_claim_is_rolled_back(ws, monkeypatch):
    path, c = ws
    plan = dm.prepare_edit(c, 5, "App Atlas", None, None, SOURCE, WHY)
    real, calls = dm.ingest, []

    def altered(conn, *args, **kwargs):
        report = real(conn, *args, **kwargs)
        calls.append(1)
        if len(calls) == 2:                                # 1: the forecast's copy at the save, 2: the save
            conn.execute("UPDATE memories SET scope = 'test' WHERE id = ?", (report.outcomes[0].memory_id,))
        return report
    monkeypatch.setattr(dm, "ingest", altered)
    before = dump(c)
    out = dm.commit_change(writer_for(path), plan)
    assert len(calls) == 2 and out.status == dm.FAILED and "is not the one checked" in out.message
    assert dump(c) == before
