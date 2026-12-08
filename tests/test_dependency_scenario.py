"""memorymesh/dependency_scenario.py: the dependency scenario as a package module, and load().

Every test uses an in-memory database or pytest's temporary folder. The protected paths are pointed at
temporary files (config.ROOT, DB_PATH and DEMO_DB_PATH are patched), so no file in data/ is opened.
"""
import ctypes
import hashlib
import importlib.util
import os
import socket
import sqlite3
import threading
from pathlib import Path

import pytest
import requests

from memorymesh import config, db, dependency_impact, dependency_scenario as scenario, extractor, llm, retrieval
from memorymesh.memory import ingest
from memorymesh.preview import state_token


def load_script():
    spec = importlib.util.spec_from_file_location("dependency_demo", config.ROOT / "scripts" / "dependency_demo.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


dd = load_script()

PROTECTED_NAMES = ["memorymesh.db", "memorymesh_demo.db", "dependency_demo.db", "dependency_demo_sandbox.db"]
FACTS = "SELECT m.id, e.name, m.attribute, m.value, m.status, m.scope FROM memories m " \
        "JOIN entities e ON e.id = m.entity_id ORDER BY m.id"


def fingerprint(path) -> str:
    return hashlib.sha256(open(path, "rb").read()).hexdigest()


@pytest.fixture
def isolated(tmp_path, monkeypatch):
    """config.ROOT, DB_PATH and DEMO_DB_PATH point into tmp_path; every protected file exists there."""
    data = tmp_path / "data"
    data.mkdir()
    monkeypatch.setattr(config, "ROOT", tmp_path)
    monkeypatch.setattr(config, "DB_PATH", tmp_path / "configured_memory.db")
    monkeypatch.setattr(config, "DEMO_DB_PATH", tmp_path / "configured_demo.db")
    for path in [config.DB_PATH, config.DEMO_DB_PATH] + [data / name for name in PROTECTED_NAMES]:
        db.connect(path).close()
    return tmp_path


def act2_reference():
    conn, check = db.connect(":memory:"), scenario.Checks(lambda line: None)
    scenario.act1(conn, check)
    scenario.act2(conn, check)
    assert check.ok
    return conn


# ---------------- the script uses the module, under the same names ----------------

@pytest.mark.parametrize("name", ["NOTES", "DEPENDENCIES", "UPSTREAM_CHANGE", "ACT3", "EXPECTED", "Checks",
                                  "_check_outcome", "_dependency_arrows", "_marks", "act1", "act2", "act3"])
def test_script_reexports_the_module_objects(name):
    assert getattr(dd, name) is getattr(scenario, name)


def test_the_script_mark_and_the_module_mark_agree():
    assert dd.MARK == scenario.DEMO_FILE_MARK == 0x4D4D4444


def test_the_script_self_check_still_passes():
    lines = []
    assert dd.run_in_memory(out=lines.append) == 0
    assert lines[-1].startswith("26/26 checks passed")


# ---------------- load() ----------------

def test_load_puts_the_act2_state_into_an_empty_file(isolated):
    target = isolated / "dependency_workspace.db"
    conn = db.connect(target)
    try:
        result = scenario.load(conn)
        assert result.memories == 8 and result.flagged == [2, 3]
        assert result.checks and all(ok for ok, _ in result.checks)
        reference = act2_reference()
        assert [tuple(r) for r in conn.execute(FACTS)] == [tuple(r) for r in reference.execute(FACTS)]
        assert dependency_impact.revalidation_reasons(conn) == dependency_impact.revalidation_reasons(reference)
        assert conn.execute("PRAGMA application_id").fetchone()[0] == 0, "a workspace never gets the script's mark"
    finally:
        conn.close()
    reopened = db.connect(target)          # what was loaded is on disk, not only in this connection
    try:
        assert reopened.execute("SELECT COUNT(*) FROM memories").fetchone()[0] == 8
    finally:
        reopened.close()


def test_act3_continues_from_a_loaded_workspace(isolated):
    conn = db.connect(isolated / "dependency_workspace.db")
    try:
        scenario.load(conn)
        check = scenario.Checks(lambda line: None)
        scenario.act3(conn, check)
        assert check.ok, [text for ok, text in check.results if not ok]
    finally:
        conn.close()


def test_load_works_in_memory():
    conn = db.connect(":memory:")
    assert scenario.load(conn).flagged == [2, 3]


def test_load_uses_no_ai_and_no_network(isolated, monkeypatch):
    calls = []
    trap = lambda *args, **kwargs: calls.append(args) or pytest.fail("AI or network was called")  # noqa: E731
    monkeypatch.setattr(config, "GEMINI_API_KEY", "fake-key-for-the-test")
    for module in (llm, extractor, retrieval):
        monkeypatch.setattr(module, "call_gemini", trap)
    monkeypatch.setattr(requests.sessions.Session, "request", trap)
    monkeypatch.setattr(socket, "getaddrinfo", trap)
    monkeypatch.setattr(socket.socket, "connect", trap)
    conn = db.connect(isolated / "dependency_workspace.db")
    try:
        assert scenario.load(conn).memories == 8
    finally:
        conn.close()
    assert calls == []


# ---------------- load() refuses, and writes nothing ----------------

@pytest.mark.parametrize("which", ["configured_memory", "configured_demo"] + PROTECTED_NAMES)
def test_load_refuses_every_protected_database(isolated, which):
    path = {"configured_memory": config.DB_PATH, "configured_demo": config.DEMO_DB_PATH}.get(
        which, isolated / "data" / which)
    before = fingerprint(path)
    conn = db.connect(path)
    try:
        with pytest.raises(scenario.UnsafeScenarioTarget, match="protected"):
            scenario.load(conn)
    finally:
        conn.close()
    assert fingerprint(path) == before


def test_load_refuses_a_file_made_by_the_demo_script_even_if_moved(isolated):
    path = isolated / "renamed_copy.db"
    conn = db.connect(path)
    conn.execute(f"PRAGMA application_id = {scenario.DEMO_FILE_MARK}")
    conn.commit()
    before = fingerprint(path)
    try:
        with pytest.raises(scenario.UnsafeScenarioTarget, match="dependency_demo.py"):
            scenario.load(conn)
    finally:
        conn.close()
    assert fingerprint(path) == before


def test_load_never_wipes_a_database_that_has_memories(isolated):
    path = isolated / "dependency_workspace.db"
    conn = db.connect(path)
    try:
        ingest(conn, "Server A uses Python 3.10 in production.", "Ops", "verified", "2026-01-01",
                        mode="rules")
        token, rows = state_token(conn), [tuple(r) for r in conn.execute(FACTS)]
        with pytest.raises(scenario.UnsafeScenarioTarget, match="not empty"):
            scenario.load(conn)
        assert state_token(conn) == token and [tuple(r) for r in conn.execute(FACTS)] == rows
    finally:
        conn.close()


def test_load_refuses_a_database_with_only_cached_ai_replies(isolated):
    conn = db.connect(isolated / "dependency_workspace.db")
    try:
        conn.execute("INSERT INTO llm_cache (key, response, created_at) VALUES ('k', 'v', '2026-01-01')")
        conn.commit()
        with pytest.raises(scenario.UnsafeScenarioTarget, match="llm_cache 1"):
            scenario.load(conn)
        assert conn.execute("SELECT COUNT(*) FROM llm_cache").fetchone()[0] == 1
    finally:
        conn.close()


def test_load_refuses_while_a_transaction_is_open(isolated):
    conn = db.connect(isolated / "dependency_workspace.db")
    try:
        conn.execute("INSERT INTO sources (name, trust_level, created_at) VALUES ('x', 'normal', '2026-01-01')")
        assert conn.in_transaction
        with pytest.raises(scenario.UnsafeScenarioTarget, match="in progress"):
            scenario.load(conn)
        conn.rollback()
        assert conn.execute("SELECT COUNT(*) FROM memories").fetchone()[0] == 0
    finally:
        conn.close()


def test_a_scenario_that_does_not_come_out_right_loads_nothing(isolated, monkeypatch):
    real_act2 = scenario.act2
    monkeypatch.setattr(scenario, "act2", lambda conn, check: real_act2(conn, check) or check(False, "forced"))
    path = isolated / "dependency_workspace.db"
    conn = db.connect(path)
    try:
        with pytest.raises(RuntimeError, match="forced"):
            scenario.load(conn)
        assert all(n == 0 for n in scenario._row_counts(conn).values())
    finally:
        conn.close()


def test_load_does_not_create_or_open_files_of_its_own(isolated):
    before = sorted(p.name for p in isolated.rglob("*"))
    conn = db.connect(":memory:")
    scenario.load(conn)
    conn.close()
    assert sorted(p.name for p in isolated.rglob("*")) == before


# ---------------- Stage 1b: other names for a protected file ----------------
# The protected stand-ins are EMPTY, so only the file check can refuse them: the emptiness check would
# let them through.

def _alias(form, protected: Path, tmp_path: Path, monkeypatch):
    s = str(protected.resolve())
    if form == "upper case":
        return s.upper()
    if form == "forward slashes":
        return s.replace("\\", "/")
    if form == "dot-dot segments":
        return str(protected.parent / ".." / protected.parent.name / protected.name)
    if form == "relative":
        monkeypatch.chdir(protected.parent)
        return protected.name
    if form == "long-path prefix":
        if os.name != "nt":
            pytest.skip("Windows path form")
        return "\\\\?\\" + s
    if form == "8.3 short name":
        if os.name != "nt":
            pytest.skip("Windows path form")
        buffer = ctypes.create_unicode_buffer(1024)
        if not ctypes.windll.kernel32.GetShortPathNameW(s, buffer, 1024) or buffer.value.lower() == s.lower():
            pytest.skip("this volume gives the file no different short name")
        return buffer.value
    if form == "hard link":
        link = tmp_path / "hard_link.db"
        try:
            os.link(protected, link)
        except OSError as exc:
            pytest.skip(f"hard links are not available here ({exc})")
        return str(link)
    if form == "symbolic link":
        link = tmp_path / "symbolic_link.db"
        try:
            os.symlink(protected, link)
        except OSError as exc:
            pytest.skip(f"creating a symbolic link needs extra rights here ({exc})")
        return str(link)
    if form == "admin share":
        if os.name != "nt":
            pytest.skip("Windows path form")
        unc = "\\\\localhost\\" + s[0] + "$" + s[2:]
        if not os.path.exists(unc):
            pytest.skip("the \\\\localhost\\C$ share is not reachable here")
        return unc
    raise AssertionError(form)


ALIASES = ["upper case", "forward slashes", "dot-dot segments", "relative", "long-path prefix", "8.3 short name",
           "hard link", "symbolic link", "admin share"]


@pytest.mark.parametrize("form", ALIASES)
@pytest.mark.parametrize("name", ["memorymesh.db", "dependency_demo_sandbox.db"])
def test_load_refuses_every_other_name_for_a_protected_file(isolated, tmp_path, monkeypatch, form, name):
    protected = isolated / "data" / name
    alias = _alias(form, protected, tmp_path, monkeypatch)
    before = fingerprint(protected)
    conn = db.connect(alias)
    try:
        with pytest.raises(scenario.UnsafeScenarioTarget, match="protected"):
            scenario.load(conn)
    finally:
        conn.close()
    assert fingerprint(protected) == before
    assert sqlite3.connect(protected).execute("SELECT COUNT(*) FROM memories").fetchone()[0] == 0


def test_load_refuses_a_protected_file_opened_through_a_uri(isolated):
    protected = isolated / "data" / "memorymesh.db"
    before = fingerprint(protected)
    for path in (str(protected), str(protected).upper()):
        conn = sqlite3.connect(f"file:{path.replace(os.sep, '/')}?mode=rw", uri=True)
        try:
            with pytest.raises(scenario.UnsafeScenarioTarget, match="protected"):
                scenario.load(conn)
        finally:
            conn.close()
    assert fingerprint(protected) == before


def test_when_identity_cannot_be_established_the_target_is_refused(isolated, monkeypatch):
    target = isolated / "dependency_workspace.db"
    conn = db.connect(target)
    before = fingerprint(target)

    def unknown(a, b):
        raise PermissionError("access denied")
    monkeypatch.setattr(scenario.os.path, "samefile", unknown)
    try:
        with pytest.raises(scenario.UnsafeScenarioTarget, match="could not be told apart"):
            scenario.load(conn)
    finally:
        monkeypatch.undo()
        conn.close()
    assert fingerprint(target) == before


def test_a_target_that_cannot_be_examined_is_refused(isolated, monkeypatch):
    target = isolated / "dependency_workspace.db"
    conn = db.connect(target)
    real_stat = os.stat

    def stat(path, *args, **kwargs):
        if str(path) == scenario._main_file(conn):
            raise PermissionError("access denied")
        return real_stat(path, *args, **kwargs)
    monkeypatch.setattr(scenario.os, "stat", stat)
    try:
        with pytest.raises(scenario.UnsafeScenarioTarget, match="could not be told apart"):
            scenario.load(conn)
    finally:
        monkeypatch.undo()
        conn.close()
    assert sqlite3.connect(target).execute("SELECT COUNT(*) FROM memories").fetchone()[0] == 0


# ---------------- Stage 1b: any kind of connection; only the main database is written ----------------

@pytest.mark.parametrize("row_factory", [None, sqlite3.Row, lambda cursor, row: dict(zip([d[0] for d in
                                                                                        cursor.description], row))],
                         ids=["tuples", "sqlite3.Row", "dicts"])
def test_load_works_whatever_the_row_factory(isolated, row_factory):
    target = isolated / "dependency_workspace.db"
    db.connect(target).close()
    conn = sqlite3.connect(target)
    conn.row_factory = row_factory
    try:
        assert scenario.load(conn).flagged == [2, 3]
    finally:
        conn.close()


def test_a_plain_connection_to_a_protected_file_is_refused(isolated):
    protected = isolated / "data" / "memorymesh_demo.db"
    before = fingerprint(protected)
    conn = sqlite3.connect(protected)            # no row factory: database_list is read by position
    try:
        with pytest.raises(scenario.UnsafeScenarioTarget, match="protected"):
            scenario.load(conn)
    finally:
        conn.close()
    assert fingerprint(protected) == before


def test_something_that_is_not_an_sqlite_connection_is_refused():
    with pytest.raises(scenario.UnsafeScenarioTarget, match="not an SQLite connection"):
        scenario.load(object())


def test_a_database_without_memorymesh_tables_is_refused_and_left_alone(isolated):
    target = isolated / "other.db"
    raw = sqlite3.connect(target)
    raw.execute("CREATE TABLE notes (id INTEGER PRIMARY KEY, text TEXT)")
    raw.commit()
    before = fingerprint(target)
    try:
        with pytest.raises(scenario.UnsafeScenarioTarget, match="differ"):
            scenario.load(raw)
    finally:
        raw.close()
    assert fingerprint(target) == before


def test_only_the_main_database_is_written_when_a_protected_file_is_attached(isolated):
    protected = isolated / "data" / "memorymesh.db"
    before = fingerprint(protected)
    conn = db.connect(isolated / "dependency_workspace.db")
    conn.execute("ATTACH DATABASE ? AS aux", (str(protected),))
    try:
        assert scenario.load(conn).memories == 8
        assert conn.execute("SELECT COUNT(*) FROM aux.memories").fetchone()[0] == 0
    finally:
        conn.close()
    assert fingerprint(protected) == before


def test_load_commits_on_an_autocommit_connection(isolated):
    target = isolated / "dependency_workspace.db"
    db.connect(target).close()
    conn = sqlite3.connect(target, autocommit=True)
    try:
        scenario.load(conn)
        assert not conn.in_transaction
    finally:
        conn.close()
    assert sqlite3.connect(target).execute("SELECT COUNT(*) FROM memories").fetchone()[0] == 8


# ---------------- Stage 1b: a failure during the copy leaves the target as it was ----------------

@pytest.mark.parametrize("journal", ["delete", "wal"])
def test_a_failure_part_way_through_the_copy_rolls_everything_back(isolated, journal):
    target = isolated / f"workspace_{journal}.db"
    conn = db.connect(target)
    assert conn.execute(f"PRAGMA journal_mode = {journal}").fetchone()[0] == journal
    if journal == "wal":
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchall()
    before = fingerprint(target)
    copied = []
    conn.create_function("copied", 1, copied.append)
    conn.execute("CREATE TEMP TRIGGER note_copy AFTER INSERT ON main.memories BEGIN SELECT copied(NEW.id); END")
    conn.execute("CREATE TEMP TRIGGER fail_copy AFTER INSERT ON main.memory_history "
                 "BEGIN SELECT RAISE(ABORT, 'simulated failure during the copy'); END")
    try:
        with pytest.raises(sqlite3.Error, match="simulated failure"):
            scenario.load(conn)
        assert len(copied) == 8, "all 8 memories were copied before the failure"
        assert not conn.in_transaction
        assert all(n == 0 for n in scenario._row_counts(conn).values())
    finally:
        conn.close()
    fresh = sqlite3.connect(target)
    try:
        assert fresh.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        assert fresh.execute("SELECT COUNT(*) FROM memories").fetchone()[0] == 0
    finally:
        fresh.close()
    assert fingerprint(target) == before
    assert not os.path.exists(str(target) + "-journal")


# ---------------- Stage 1b: other connections cannot race the load ----------------

def test_rows_added_by_another_connection_during_the_build_are_never_overwritten(isolated, monkeypatch):
    target = isolated / "dependency_workspace.db"
    conn, other = db.connect(target), db.connect(target)
    real_act2 = scenario.act2

    def act2_while_someone_writes(staging, check):
        real_act2(staging, check)
        ingest(other, "Server A uses Python 3.10 in production.", "Ops", "verified", "2026-01-01", mode="rules")
    monkeypatch.setattr(scenario, "act2", act2_while_someone_writes)
    try:
        with pytest.raises(scenario.UnsafeScenarioTarget, match="not empty"):
            scenario.load(conn)
        assert [r["value"] for r in conn.execute("SELECT value FROM memories")] == ["3.10"]
    finally:
        conn.close()
        other.close()


def test_the_write_lock_is_held_for_the_whole_copy(isolated):
    target = isolated / "dependency_workspace.db"
    conn = db.connect(target)
    other = sqlite3.connect(target, timeout=0)
    attempts = []

    def try_to_write(memory_id):
        try:
            other.execute("INSERT INTO sources (name, trust_level, created_at) VALUES (?, 'normal', 'x')",
                          (f"intruder {memory_id}",))
            other.commit()
            attempts.append("written")
        except sqlite3.OperationalError as exc:
            attempts.append(str(exc))
    conn.create_function("try_to_write", 1, try_to_write)
    conn.execute("CREATE TEMP TRIGGER intrude AFTER INSERT ON main.memories BEGIN SELECT try_to_write(NEW.id); END")
    try:
        assert scenario.load(conn).memories == 8
    finally:
        conn.close()
        other.close()
    assert attempts and all(a == "database is locked" for a in attempts), attempts
    assert sqlite3.connect(target).execute("SELECT COUNT(*) FROM sources WHERE name LIKE 'intruder%'").fetchone()[0] == 0


def test_load_fails_cleanly_when_another_connection_holds_the_write_lock(isolated):
    target = isolated / "dependency_workspace.db"
    db.connect(target).close()
    holder = sqlite3.connect(target)
    holder.execute("BEGIN IMMEDIATE")
    conn = sqlite3.connect(target, timeout=0.2)
    try:
        with pytest.raises(sqlite3.OperationalError, match="locked"):
            scenario.load(conn)
        assert not conn.in_transaction
    finally:
        conn.close()
        holder.rollback()
        holder.close()
    assert sqlite3.connect(target).execute("SELECT COUNT(*) FROM memories").fetchone()[0] == 0


@pytest.mark.parametrize("round_", range(5))
def test_two_loads_at_once_on_two_connections_load_the_scenario_exactly_once(isolated, round_):
    target = isolated / f"race_{round_}.db"
    db.connect(target).close()
    barrier, outcomes = threading.Barrier(2), []

    def run():
        conn = db.connect(target)
        try:
            barrier.wait()
            scenario.load(conn)
            outcomes.append("loaded")
        except (scenario.UnsafeScenarioTarget, sqlite3.OperationalError) as exc:
            outcomes.append(type(exc).__name__)
        finally:
            conn.close()
    threads = [threading.Thread(target=run) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(60)
    assert sorted(outcomes).count("loaded") == 1, outcomes
    check = sqlite3.connect(target)
    try:
        assert check.execute("SELECT COUNT(*) FROM memories").fetchone()[0] == 8
        assert check.execute("SELECT COUNT(*) FROM entities").fetchone()[0] == 4
    finally:
        check.close()
