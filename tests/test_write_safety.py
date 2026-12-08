"""Stage 4D-0: database write safety across concurrent sessions (temporary databases only).

Each scenario is run twice:
  * reference_*: the way the app wrote before 4D-0 (one connection shared by every session, or a check
    made outside the write). The failure the 4D audit found is reproduced, deterministically.
  * the same interleaving through ui.state.write_connection(): the app write lock plus a dedicated
    connection. The failure cannot happen.

Interleavings are forced with Gate: the first call of a function pauses (in Python, between SQLite calls)
until released. The reference tests take turns on the shared connection and never call SQLite from two
threads at the same moment, so they cannot crash; they reproduce the logical races exactly.
"""
import hashlib
import sqlite3
import threading
import time

import pytest
import streamlit as st
from streamlit.testing.v1 import AppTest

from memorymesh import config, db, memory, preview as preview_module
from memorymesh.memory import ingest, open_reviews, resolve_review
from memorymesh.preview import StalePreview, commit, preview
from ui import state

APP = config.ROOT / "app.py"
WORKSPACE = state.DEPENDENCY_WORKSPACE
REPLACE_NOTE = "On 2026-03-01, Server Orion migrated to Python 3.12 in production."
SAME_NOTE = "Server Orion uses Python 3.11 in production."
WAIT = 5


# ---------------- helpers ----------------

class Gate:
    """Wraps module.name: the first call (optionally after running the real function) signals `entered`
    and waits for `release`. Later calls run normally."""

    def __init__(self, monkeypatch, module, name, after=False):
        self.entered, self.release, self.used, self.after = threading.Event(), threading.Event(), False, after
        real = getattr(module, name)

        def gated(*args, **kwargs):
            first, self.used = not self.used, True
            if first and not self.after:
                self.pause()
            result = real(*args, **kwargs)
            if first and self.after:
                self.pause()
            return result
        monkeypatch.setattr(module, name, gated)

    def pause(self):
        self.entered.set()
        assert self.release.wait(WAIT), "the paused thread was never released"


class Worker(threading.Thread):
    """Runs fn in a thread and keeps its result or exception, and when it finished."""

    def __init__(self, fn):
        super().__init__(daemon=True)
        self.fn, self.result, self.error, self.started_at, self.done_at = fn, None, None, None, None
        self.trying = threading.Event()

    def run(self):
        self.trying.set()
        self.started_at = time.monotonic()
        try:
            self.result = self.fn()
        except BaseException as exc:          # noqa: BLE001  (kept for the assertion)
            self.error = exc
        self.done_at = time.monotonic()

    def finish(self):
        self.join(WAIT)
        assert not self.is_alive(), "the worker did not finish"
        return self


def blocked(worker) -> bool:
    """The worker has started and, a moment later, still has not finished: it is waiting for the lock."""
    assert worker.trying.wait(WAIT)
    time.sleep(0.3)
    return worker.is_alive()


def note(conn, text, source="Ops Wiki", trust="verified", date="2026-01-04"):
    return ingest(conn, text, source, trust, date, mode="rules")


def python_rows(path) -> list:
    c = sqlite3.connect(str(path))
    try:
        return [tuple(r) for r in c.execute(
            "SELECT id, value, status FROM memories WHERE attribute = 'python_version' ORDER BY id")]
    finally:
        c.close()


def active_values(path) -> list:
    return [value for _, value, status in python_rows(path) if status == "active"]


def count(path, sql, *args) -> int:
    c = sqlite3.connect(str(path))
    try:
        return c.execute(sql, args).fetchone()[0]
    finally:
        c.close()


def superseded(path, memory_id=1) -> int:
    return count(path, "SELECT COUNT(*) FROM memory_history WHERE memory_id = ? AND field = 'status' "
                       "AND old_value = 'active'", memory_id)


def fingerprint(path) -> str:
    return hashlib.sha256(open(path, "rb").read()).hexdigest()


@pytest.fixture
def paths(tmp_path, monkeypatch):
    """Three temporary databases. The workspace holds M1 (Server Orion 3.11, verified) and knows the
    sources the tests use, so no test races on creating a source unless it means to."""
    paths = {name: tmp_path / f"{name}.db" for name in ("mine", "sandbox", "workspace")}
    monkeypatch.setattr(config, "DB_PATH", paths["mine"])
    monkeypatch.setattr(config, "DEMO_DB_PATH", paths["sandbox"])
    monkeypatch.setattr(config, "DEPENDENCY_DB_PATH", paths["workspace"])
    monkeypatch.setattr(config, "EXTRACTION_MODE", "rules")
    for name, subject in (("mine", "Server Mine"), ("sandbox", "Server Sandbox"), ("workspace", "Server Orion")):
        c = db.connect(paths[name])
        note(c, f"{subject} uses Python 3.11 in production.")
        with c:
            for source in ("SRE Lead", "Me", "Dev Chat"):
                db.get_or_create_source(c, source, "normal")
        c.close()
    st.cache_resource.clear()
    yield paths
    st.cache_resource.clear()


def shared(paths):
    """The old model: the one cached connection every session used."""
    return state.get_conn(str(paths["workspace"]))


# ---------------- A. concurrent ingestion ----------------

def test_reference_shared_connection_ingestion_duplicates_the_current_value(paths, monkeypatch):
    gate = Gate(monkeypatch, memory, "decide", after=True)          # A pauses after deciding, before applying
    conn = shared(paths)
    a = Worker(lambda: note(conn, REPLACE_NOTE, "SRE Lead", "normal", "2026-03-02"))
    a.start()
    assert gate.entered.wait(WAIT)
    b = note(conn, REPLACE_NOTE, "SRE Lead", "normal", "2026-03-02")   # session B, same connection
    gate.release.set()
    a.finish()
    assert a.error is None and b.error is None                      # both report success...
    assert active_values(paths["workspace"]) == ["3.12", "3.12"]   # ...and leave two current values
    assert superseded(paths["workspace"]) == 2                      # and M1 'stopped being current' twice


def test_concurrent_ingestion_through_write_connection_is_serialised(paths, monkeypatch):
    gate = Gate(monkeypatch, memory, "decide", after=True)

    def save():
        with state.write_connection(WORKSPACE) as conn:
            return note(conn, REPLACE_NOTE, "SRE Lead", "normal", "2026-03-02")
    a, b = Worker(save), Worker(save)
    a.start()
    assert gate.entered.wait(WAIT)
    b.start()
    assert blocked(b)                                                 # B waits for A's whole operation
    gate.release.set()
    a.finish(), b.finish()
    assert a.error is None and b.error is None
    assert [f"{o.decision.decision}/{o.decision.sub_type}" for o in a.result.outcomes] == ["REPLACE/supersede"]
    assert [f"{o.decision.decision}/{o.decision.sub_type}" for o in b.result.outcomes] == ["MODIFY/reinforce"]
    assert active_values(paths["workspace"]) == ["3.12"] and superseded(paths["workspace"]) == 1
    assert b.started_at < a.done_at                                   # B really tried while A was writing


def test_two_new_sources_at_once_do_not_collide(paths):
    """get_or_create_source checks then inserts: serialised writes never race on the same new name."""
    def save(i):
        with state.write_connection(WORKSPACE) as conn:
            return note(conn, f"App Bravo{i} uses Python 3.11 in production.", "New Team", "normal")
    workers = [Worker(lambda i=i: save(i)) for i in range(4)]
    [w.start() for w in workers]
    [w.finish() for w in workers]
    assert [w.error for w in workers] == [None] * 4
    assert count(paths["workspace"], "SELECT COUNT(*) FROM sources WHERE name = 'New Team'") == 1


# ---------------- B. transaction isolation ----------------

def test_reference_shared_connection_commits_another_sessions_unfinished_write(paths):
    conn, wrote, b_done = shared(paths), threading.Event(), threading.Event()

    def a():
        with conn:
            conn.execute("INSERT INTO entities (key, name) VALUES ('half', 'Half-written by A')")
            wrote.set()
            assert b_done.wait(WAIT)
            raise RuntimeError("A fails after its first write")
    worker = Worker(a)
    worker.start()
    assert wrote.wait(WAIT)
    with conn:                                                        # session B's own small write
        conn.execute("INSERT INTO entities (key, name) VALUES ('b', 'Written by B')")
    b_done.set()
    worker.finish()
    assert isinstance(worker.error, RuntimeError)
    names = [r[0] for r in conn.execute("SELECT name FROM entities ORDER BY id")]
    assert "Half-written by A" in names                               # A's rollback could not undo it


def test_a_failed_write_cannot_be_committed_by_another_session(paths):
    wrote, reader_saw = threading.Event(), {}
    release = threading.Event()

    def a():
        with state.write_connection(WORKSPACE) as conn:
            with conn:
                conn.execute("INSERT INTO entities (key, name) VALUES ('half', 'Half-written by A')")
                wrote.set()
                assert release.wait(WAIT)
                raise RuntimeError("A fails after its first write")

    def b():
        with state.write_connection(WORKSPACE) as conn:
            with conn:
                conn.execute("INSERT INTO entities (key, name) VALUES ('b', 'Written by B')")
    wa, wb = Worker(a), Worker(b)
    wa.start()
    assert wrote.wait(WAIT)
    wb.start()
    assert blocked(wb)
    reader_saw["shared"] = [r[0] for r in shared(paths).execute("SELECT name FROM entities")]
    release.set()
    wa.finish(), wb.finish()
    assert isinstance(wa.error, RuntimeError) and wb.error is None
    assert "Half-written by A" not in reader_saw["shared"]           # a reader never saw the unfinished write
    names = [r[0] for r in shared(paths).execute("SELECT name FROM entities ORDER BY id")]
    assert "Half-written by A" not in names and "Written by B" in names


def test_reference_shared_connection_readers_see_a_half_applied_replacement(paths, monkeypatch):
    gate = Gate(monkeypatch, memory, "_record_decision")              # new row inserted, old one ended, no decision yet
    conn = shared(paths)
    a = Worker(lambda: note(conn, REPLACE_NOTE, "SRE Lead", "normal", "2026-03-02"))
    a.start()
    assert gate.entered.wait(WAIT)
    seen = [tuple(r) for r in conn.execute(
        "SELECT id, value, status FROM memories WHERE attribute = 'python_version' ORDER BY id")]
    gate.release.set()
    a.finish()
    assert seen == [(1, "3.11", "historical"), (2, "3.12", "active")]   # uncommitted, and no decision yet


def test_readers_see_only_committed_data_while_a_write_is_in_progress(paths, monkeypatch):
    gate = Gate(monkeypatch, memory, "_record_decision")

    def save():
        with state.write_connection(WORKSPACE) as conn:
            return note(conn, REPLACE_NOTE, "SRE Lead", "normal", "2026-03-02")
    a = Worker(save)
    a.start()
    assert gate.entered.wait(WAIT)
    seen = [tuple(r) for r in shared(paths).execute(
        "SELECT id, value, status FROM memories WHERE attribute = 'python_version' ORDER BY id")]
    gate.release.set()
    a.finish()
    assert a.error is None
    assert seen == [(1, "3.11", "active")]                            # the last committed state
    assert python_rows(paths["workspace"]) == [(1, "3.11", "historical"), (2, "3.12", "active")]


# ---------------- C. concurrent review ----------------

@pytest.fixture
def pending(paths):
    c = db.connect(paths["workspace"])
    note(c, "Server Orion uses Python 3.10 in production.", "Dev Chat", "normal", "2026-01-06")   # REVIEW/conflict
    item = open_reviews(c)[0]["id"]
    c.close()
    st.cache_resource.clear()
    return item


def human_decisions(path) -> list:
    c = sqlite3.connect(str(path))
    try:
        return [tuple(r) for r in c.execute("SELECT decision, sub_type FROM decisions WHERE decided_by = 'human'")]
    finally:
        c.close()


def test_reference_two_reviewers_both_resolve_the_same_review(paths, pending, monkeypatch):
    gate = Gate(monkeypatch, memory, "_check_review_is_safe", after=True)   # checked, not yet written
    conn = shared(paths)
    a = Worker(lambda: resolve_review(conn, pending, "accept_new"))
    a.start()
    assert gate.entered.wait(WAIT)
    resolve_review(conn, pending, "keep_existing")                   # reviewer B, same moment
    gate.release.set()
    a.finish()
    assert a.error is None
    assert sorted(human_decisions(paths["workspace"])) == [("REJECT", "human_reject"), ("REPLACE", "human_accept")]


def test_only_one_reviewer_can_resolve_a_review(paths, pending, monkeypatch):
    gate = Gate(monkeypatch, memory, "_check_review_is_safe", after=True)

    def decide(choice):
        with state.write_connection(WORKSPACE) as conn:
            return resolve_review(conn, pending, choice)
    a, b = Worker(lambda: decide("accept_new")), Worker(lambda: decide("keep_existing"))
    a.start()
    assert gate.entered.wait(WAIT)
    b.start()
    assert blocked(b)
    gate.release.set()
    a.finish(), b.finish()
    assert a.error is None and a.result.sub_type == "human_accept"
    assert isinstance(b.error, ValueError) and "not waiting for review" in str(b.error)
    assert human_decisions(paths["workspace"]) == [("REPLACE", "human_accept")]
    assert count(paths["workspace"], "SELECT COUNT(*) FROM memory_history WHERE memory_id = ? "
                                     "AND change LIKE 'review_%'", pending) == 1
    assert python_rows(paths["workspace"]) == [(1, "3.11", "historical"), (pending, "3.10", "active")]


# ---------------- D. the same preview committed twice at once ----------------

def evidence_on_m1(path) -> int:
    return count(path, "SELECT COUNT(*) FROM evidence WHERE memory_id = 1")


def test_reference_a_preview_committed_twice_at_once_saves_twice(paths, monkeypatch):
    conn = shared(paths)
    result = preview(conn, SAME_NOTE, "Me", "normal", mode="rules")
    gate = Gate(monkeypatch, preview_module, "ingest")              # commit: staleness checked, not yet saved
    a = Worker(lambda: commit(conn, result))
    a.start()
    assert gate.entered.wait(WAIT)
    commit(conn, result)                                             # the second submission is not stale yet
    gate.release.set()
    a.finish()
    assert a.error is None
    assert evidence_on_m1(paths["workspace"]) == 3                   # the original plus two copies


def test_a_preview_committed_twice_at_once_is_saved_once(paths, monkeypatch):
    result = preview(shared(paths), SAME_NOTE, "Me", "normal", mode="rules")
    observations = count(paths["workspace"], "SELECT COUNT(*) FROM observations")
    gate = Gate(monkeypatch, preview_module, "ingest")

    def save():
        with state.write_connection(WORKSPACE) as conn:
            return commit(conn, result)
    a, b = Worker(save), Worker(save)
    a.start()
    assert gate.entered.wait(WAIT)
    b.start()
    assert blocked(b)
    gate.release.set()
    a.finish(), b.finish()
    assert a.error is None and [o.decision.sub_type for o in a.result.outcomes] == ["reinforce"]
    assert isinstance(b.error, StalePreview)
    assert evidence_on_m1(paths["workspace"]) == 2
    assert count(paths["workspace"], "SELECT COUNT(*) FROM observations") == observations + 1
    assert count(paths["workspace"], "SELECT COUNT(*) FROM memory_history WHERE change = 'reinforced'") == 1


# ---------------- E. the value changes between a preview's check and its save ----------------

def test_reference_a_replacement_between_check_and_save_changes_what_is_saved(paths, monkeypatch):
    conn = shared(paths)
    result = preview(conn, SAME_NOTE, "Me", "normal", mode="rules")
    assert [d.sub_type for d in result.decisions] == ["reinforce"]    # what the person was shown
    gate = Gate(monkeypatch, preview_module, "ingest")
    a = Worker(lambda: commit(conn, result))
    a.start()
    assert gate.entered.wait(WAIT)
    note(conn, REPLACE_NOTE, "SRE Lead", "normal", "2026-03-02")      # another session replaces M1
    gate.release.set()
    a.finish()
    assert a.error is None
    assert [o.decision.decision for o in a.result.outcomes] == ["REVIEW"]   # saved, but not what was shown
    assert evidence_on_m1(paths["workspace"]) == 1


def test_a_replacement_saved_first_makes_the_preview_stale(paths):
    result = preview(shared(paths), SAME_NOTE, "Me", "normal", mode="rules")
    with state.write_connection(WORKSPACE) as conn:
        note(conn, REPLACE_NOTE, "SRE Lead", "normal", "2026-03-02")
    observations = count(paths["workspace"], "SELECT COUNT(*) FROM observations")
    with pytest.raises(StalePreview), state.write_connection(WORKSPACE) as conn:
        commit(conn, result)
    assert evidence_on_m1(paths["workspace"]) == 1                    # M1 was not 'confirmed' after it ended
    assert count(paths["workspace"], "SELECT COUNT(*) FROM observations") == observations
    assert open_reviews(shared(paths)) == []


def test_a_replacement_during_a_save_waits_and_the_save_is_exactly_what_was_shown(paths, monkeypatch):
    result = preview(shared(paths), SAME_NOTE, "Me", "normal", mode="rules")
    gate = Gate(monkeypatch, preview_module, "ingest")

    def confirm():
        with state.write_connection(WORKSPACE) as conn:
            return commit(conn, result)

    def replace():
        with state.write_connection(WORKSPACE) as conn:
            return note(conn, REPLACE_NOTE, "SRE Lead", "normal", "2026-03-02")
    a, b = Worker(confirm), Worker(replace)
    a.start()
    assert gate.entered.wait(WAIT)
    b.start()
    assert blocked(b)
    gate.release.set()
    a.finish(), b.finish()
    assert a.error is None and b.error is None
    assert [(o.decision.decision, o.decision.sub_type, o.memory_id) for o in a.result.outcomes] == \
        [("MODIFY", "reinforce", 1)]                                   # exactly the previewed decision
    assert [(o.decision.decision, o.decision.target_id) for o in b.result.outcomes] == [("REPLACE", 1)]
    assert evidence_on_m1(paths["workspace"]) == 2 and open_reviews(shared(paths)) == []
    assert active_values(paths["workspace"]) == ["3.12"] and superseded(paths["workspace"]) == 1


# ---------------- F. rollback, closing, the lock is always released ----------------

@pytest.fixture
def opened(monkeypatch):
    conns, real = [], db.connect

    def spy(path=None):
        conn = real(path)
        conns.append(conn)
        return conn
    monkeypatch.setattr(db, "connect", spy)
    return conns


def closed(conn) -> bool:
    try:
        conn.execute("SELECT 1")
    except sqlite3.ProgrammingError:
        return True
    return False


def lock_is_free() -> bool:
    free = {}

    def probe():
        free["ok"] = state.WRITE_LOCK.acquire(blocking=False)
        if free["ok"]:
            state.WRITE_LOCK.release()
    t = threading.Thread(target=probe)
    t.start(), t.join(WAIT)
    return free["ok"]


def test_a_failure_in_the_middle_of_a_save_leaves_nothing_and_reports_no_success(paths, opened, monkeypatch):
    real_history, calls = memory._history, []

    def failing(*args, **kwargs):
        calls.append(args)
        if len(calls) == 2:                       # after the new row and the first history row
            raise RuntimeError("disk trouble")
        return real_history(*args, **kwargs)
    monkeypatch.setattr(memory, "_history", failing)
    before = {t: count(paths["workspace"], f"SELECT COUNT(*) FROM {t}") for t in ("memories", "decisions", "evidence")}
    report = None
    with pytest.raises(RuntimeError, match="disk trouble"):
        with state.write_connection(WORKSPACE) as conn:
            report = note(conn, REPLACE_NOTE, "SRE Lead", "normal", "2026-03-02")
    assert report is None                                             # no result, so no success to show
    assert {t: count(paths["workspace"], f"SELECT COUNT(*) FROM {t}") for t in before} == before
    assert python_rows(paths["workspace"]) == [(1, "3.11", "active")]
    assert count(paths["workspace"], "SELECT COUNT(*) FROM observations WHERE extraction_method = 'failed'") == 1
    assert opened and all(closed(c) for c in opened) and lock_is_free()


def test_an_unfinished_transaction_is_rolled_back_and_the_connection_closed(paths, opened):
    with pytest.raises(RuntimeError):
        with state.write_connection(WORKSPACE) as conn:
            conn.execute("INSERT INTO entities (key, name) VALUES ('left', 'Left open')")   # no 'with conn:'
            assert conn.in_transaction
            raise RuntimeError("stop")
    assert count(paths["workspace"], "SELECT COUNT(*) FROM entities WHERE key = 'left'") == 0
    assert len(opened) == 1 and closed(opened[0]) and lock_is_free()


def test_a_normal_write_is_committed_and_its_connection_closed(paths, opened):
    with state.write_connection(WORKSPACE) as conn:
        assert conn is opened[0] and conn is not shared(paths)       # its own connection, never the shared one
        note(conn, "App Nimbus uses Python 3.11 in production.")
    assert active_values(paths["workspace"]) == ["3.11", "3.11"]     # committed (Server Orion and App Nimbus)
    assert closed(conn) and not closed(shared(paths)) and lock_is_free()


def test_a_colliding_store_is_refused_before_anything_is_opened(paths, opened, monkeypatch):
    monkeypatch.setattr(config, "DEPENDENCY_DB_PATH", paths["mine"])
    with pytest.raises(state.WorkspaceConfigError):
        with state.write_connection(WORKSPACE):
            pass
    assert opened == [] and lock_is_free()


def test_an_in_memory_store_writes_through_its_only_connection(paths, monkeypatch):
    monkeypatch.setattr(config, "DB_PATH", config.resolve_db_path(":memory:"))
    st.cache_resource.clear()
    with state.write_connection(state.MY_MEMORY) as conn:
        assert conn is state.get_conn(":memory:")
        note(conn, "Server Memory uses Python 3.11 in production.")
    assert state.get_conn(":memory:").execute("SELECT COUNT(*) FROM memories").fetchone()[0] == 1


# ---------------- the scenario loader shares the write lock, without deadlock ----------------

def test_the_scenario_loader_waits_for_a_write_in_progress(paths, monkeypatch, tmp_path):
    monkeypatch.setattr(config, "DEPENDENCY_DB_PATH", tmp_path / "fresh.db")
    st.cache_resource.clear()
    release = threading.Event()

    def writer():
        with state.write_connection(state.MY_MEMORY) as conn:
            assert release.wait(WAIT)
            note(conn, "Server Other uses Python 3.10 in production.")
    w = Worker(writer)
    w.start()
    assert w.trying.wait(WAIT)
    time.sleep(0.2)
    loader = Worker(state.load_dependency_scenario)
    loader.start()
    assert blocked(loader)                                            # the load waits for the write
    release.set()
    w.finish(), loader.finish()
    assert w.error is None and loader.error is None and loader.result.memories == 8
    assert lock_is_free() and not state.DEPENDENCY_LOAD_LOCK.locked()


# ---------------- G and H: the app itself (AppTest) ----------------

def start() -> AppTest:
    return AppTest.from_file(str(APP), default_timeout=60).run()


def save_note(at, text, day="2026-07-01"):
    import datetime
    at.switch_page("app_pages/capture.py").run()
    at.text_area[0].set_value(text)
    at.date_input[0].set_value(datetime.date.fromisoformat(day))
    at.get("form_submit_button")[0].click().run()
    assert not at.exception, at.exception
    held = at.session_state["capture_preview"]
    at.button(key="capture_confirm").click().run()
    assert not at.exception, at.exception
    return held


def shared_writes(paths) -> dict:
    """Rows changed through each store's shared (cached) connection: must stay 0."""
    return {name: state.get_conn(str(path)).total_changes for name, path in paths.items()}


def test_a_duplicate_confirm_of_the_same_preview_is_refused(paths):
    at = start()
    held = save_note(at, "Server Mine uses Python 3.11 in production.")
    observations = count(paths["mine"], "SELECT COUNT(*) FROM observations")
    at.session_state["capture_preview"] = held                        # the same submission arrives again
    at.run()
    at.button(key="capture_confirm").click().run()
    assert not at.exception
    assert any("Nothing was saved" in e.value for e in at.error)
    assert count(paths["mine"], "SELECT COUNT(*) FROM observations") == observations
    assert shared_writes(paths) == {"mine": 0, "sandbox": 0, "workspace": 0}


def test_every_app_write_uses_its_own_connection_and_stays_in_its_workspace(paths, pending):
    before = {name: fingerprint(path) for name, path in paths.items()}
    at = start()
    at.sidebar.radio(key=state.WORKSPACE_KEY).set_value(state.DEPENDENCY).run()
    save_note(at, "App Ledger uses Python 3.12 in production.")
    at.switch_page("app_pages/intelligence.py").run()
    at.button(key=f"save_{pending}").click().run()                    # the default choice
    assert not at.exception, at.exception
    assert fingerprint(paths["mine"]) == before["mine"] and fingerprint(paths["sandbox"]) == before["sandbox"]
    assert fingerprint(paths["workspace"]) != before["workspace"]
    assert count(paths["workspace"], "SELECT COUNT(*) FROM decisions WHERE decided_by = 'human'") == 1
    assert shared_writes(paths) == {"mine": 0, "sandbox": 0, "workspace": 0}


def test_reset_and_demo_replay_use_their_own_connection(paths):
    at = start()
    at.sidebar.checkbox(key="confirm_reset_my_memory").check().run()
    next(b for b in at.sidebar.button if b.label == "Reset memory").click().run()
    assert not at.exception and count(paths["mine"], "SELECT COUNT(*) FROM memories") == 0
    at.sidebar.radio(key=state.STORE_KEY).set_value(state.DEMO_SANDBOX).run()
    at.sidebar.checkbox(key="confirm_demo_replay").check().run()
    next(b for b in at.sidebar.button if b.label == "Load demo scenario").click().run()
    assert not at.exception and count(paths["sandbox"], "SELECT COUNT(*) FROM memories") > 1
    assert shared_writes(paths) == {"mine": 0, "sandbox": 0, "workspace": 0}


def test_the_write_sites_never_write_through_the_shared_connection():
    """Source check: each UI write entry point opens state.write_connection()."""
    for path, call in (("ui/impact.py", "commit(conn, result)"), ("app_pages/intelligence.py", "resolve_review(writer,"),
                       ("app.py", "db.reset(conn)"), ("app.py", "demo.replay(conn)")):
        source = (config.ROOT / path).read_text(encoding="utf-8")
        assert "state.write_connection(" in source and call in source, (path, call)
    assert "commit(state.conn()" not in (config.ROOT / "ui/impact.py").read_text(encoding="utf-8")
    assert "resolve_review(conn," not in (config.ROOT / "app_pages/intelligence.py").read_text(encoding="utf-8")
