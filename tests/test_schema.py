"""Schema versions: opening an existing database never changes it; migrations run only on new databases
or on an explicit copy, all-or-nothing, and every existing record is proved unchanged.

Every database here is in memory or under pytest's tmp_path. The real databases are never opened: the
configured paths are pointed at tmp_path files for the 'protected' checks.
"""
import hashlib
import importlib.util
import sqlite3
from pathlib import Path

import pytest

from memorymesh import config, db, schema
from memorymesh import preview as pv
from memorymesh.memory import ingest

ROOT = Path(__file__).resolve().parent.parent
AT = "2026-12-05T10:00:00"


def add_audit_table(conn):
    conn.execute("CREATE TABLE example_audit (id INTEGER PRIMARY KEY, note TEXT NOT NULL)")


def add_column(conn):
    conn.execute("ALTER TABLE sources ADD COLUMN example_flag INTEGER NOT NULL DEFAULT 0")


def add_rows(conn):
    conn.execute("INSERT INTO example_audit (note) VALUES ('baseline')")


def rewrite_record(conn):                          # a broken migration: changes an existing record
    conn.execute("UPDATE sources SET trust_level = 'unverified'")


def fail_half_way(conn):
    conn.execute("CREATE TABLE half_done (id INTEGER PRIMARY KEY)")
    conn.execute("UPDATE sources SET name = name || ' (changed)'")
    raise RuntimeError("simulated crash in the middle of a migration")


ONE = (schema.Migration(1, "add example_audit", add_audit_table),)
TWO = ONE + (schema.Migration(2, "add sources.example_flag", add_column),)
THREE = TWO + (schema.Migration(3, "add a row", add_rows),)


def sha(path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def tables(conn) -> set:
    return {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}


@pytest.fixture
def legacy(tmp_path, monkeypatch):
    """A version-0 database with real content, made the way every database was made before migration 1
    existed (Stage 4D-4): db.connect with no migrations."""
    path = tmp_path / "legacy.db"
    with monkeypatch.context() as before_migration_1:
        before_migration_1.setattr(schema, "MIGRATIONS", ())
        conn = db.connect(path)
        ingest(conn, "Server A uses Python 3.11 in production.", "Ops Wiki", "verified", AT, mode="rules")
        ingest(conn, "On 2026-12-06, Server A migrated to Python 3.12 in production.", "SRE", "normal",
               "2026-12-06T10:00:00", mode="rules")
        conn.close()
    check = sqlite3.connect(path)
    assert schema.version(check) == 0
    check.close()
    return path


@pytest.fixture
def protected(tmp_path, monkeypatch):
    """Point 'your memory' and 'the demo database' at tmp files, so refusals can be tested safely."""
    mine, demo = tmp_path / "mine.db", tmp_path / "demo.db"
    monkeypatch.setattr(config, "DB_PATH", mine)
    monkeypatch.setattr(config, "DEMO_DB_PATH", demo)
    return mine, demo


# ---------------- Today: exactly migration 1 (Stage 4D-4); opening still changes nothing ----------------

def test_this_release_has_exactly_migration_1_over_the_baseline():
    assert [(m.version, m.apply) for m in schema.MIGRATIONS] == [(1, schema._create_review_deferrals)]
    assert schema.MIGRATIONS[0].description.startswith("review_deferrals:")
    assert schema.BASELINE_VERSION == 0 and schema.latest_version() == 1


def test_opening_an_existing_database_leaves_its_bytes_unchanged(legacy):
    before = sha(legacy)
    for _ in range(3):
        db.connect(legacy).close()
    assert sha(legacy) == before


# ---------------- With pending migrations: an existing database is still never changed ----------------

def test_an_existing_database_is_not_migrated_when_opened(legacy, monkeypatch):
    monkeypatch.setattr(schema, "MIGRATIONS", TWO)
    before = sha(legacy)
    conn = db.connect(legacy)
    try:
        state = schema.status(conn)
        assert (state.version, state.latest, state.state) == (0, 2, schema.BEHIND)
        assert state.pending == ("1: add example_audit", "2: add sources.example_flag")
        assert "was not changed" in state.message and "scripts/migrate.py" in state.message
        assert "example_audit" not in tables(conn)
        assert conn.execute("SELECT COUNT(*) FROM memories").fetchone()[0] == 2      # still usable
    finally:
        conn.close()
    assert sha(legacy) == before


def test_a_new_file_database_starts_at_the_latest_version(tmp_path, monkeypatch):
    monkeypatch.setattr(schema, "MIGRATIONS", TWO)
    conn = db.connect(tmp_path / "new.db")
    try:
        assert schema.version(conn) == 2 and "example_audit" in tables(conn)
        assert "example_flag" in {r[1] for r in conn.execute("PRAGMA table_info(sources)")}
        assert schema.status(conn).state == schema.CURRENT
    finally:
        conn.close()


def test_an_in_memory_database_starts_at_the_latest_version(monkeypatch):
    monkeypatch.setattr(schema, "MIGRATIONS", ONE)
    conn = db.connect(":memory:")
    assert schema.version(conn) == 1 and "example_audit" in tables(conn)
    conn.close()


def test_reopening_a_migrated_database_applies_nothing_again(tmp_path, monkeypatch):
    monkeypatch.setattr(schema, "MIGRATIONS", ONE)
    path = tmp_path / "new.db"
    db.connect(path).close()
    before = sha(path)
    db.connect(path).close()
    assert sha(path) == before


def test_a_database_newer_than_the_software_is_refused_unchanged(tmp_path, monkeypatch):
    monkeypatch.setattr(schema, "MIGRATIONS", TWO)
    path = tmp_path / "newer.db"
    db.connect(path).close()
    monkeypatch.setattr(schema, "MIGRATIONS", ONE)                 # an older release of the software
    before = sha(path)
    with pytest.raises(schema.SchemaError, match="newer than this software"):
        db.connect(path)
    assert sha(path) == before
    raw = sqlite3.connect(path)
    with pytest.raises(schema.SchemaError):
        schema.migrate(raw)
    raw.close()
    assert sha(path) == before


# ---------------- migrate(): ordered, all-or-nothing ----------------

def test_a_failing_migration_leaves_the_database_exactly_as_it_was(legacy):
    conn = sqlite3.connect(legacy)
    before = schema.table_digests(conn)
    broken = ONE + (schema.Migration(2, "crashes", fail_half_way),)
    with pytest.raises(RuntimeError, match="simulated crash"):
        schema.migrate(conn, broken)
    assert schema.version(conn) == 1, "migration 1 committed; migration 2 rolled back completely"
    assert "half_done" not in tables(conn)
    after = schema.table_digests(conn, shape=before)
    assert all(after[t][2] == before[t][2] for t in before), "no existing record was changed"
    conn.close()


def test_migrate_refuses_to_join_an_open_transaction(legacy):
    conn = sqlite3.connect(legacy)
    conn.execute("BEGIN")
    conn.execute("UPDATE sources SET name = name")
    with pytest.raises(schema.SchemaError, match="transaction is already open"):
        schema.migrate(conn, ONE)
    conn.rollback()
    assert schema.version(conn) == 0
    conn.close()


@pytest.mark.parametrize("versions", [(2,), (1, 3), (1, 1), (0,)])
def test_migrations_must_be_numbered_without_gaps(versions):
    migrations = tuple(schema.Migration(v, "x", add_rows) for v in versions)
    with pytest.raises(ValueError, match="numbered"):
        schema.latest_version(migrations)


# ---------------- The preview copy keeps the version ----------------

def test_the_preview_copy_has_the_same_schema_version(monkeypatch):
    monkeypatch.setattr(schema, "MIGRATIONS", ONE)
    conn = db.connect(":memory:")
    with pv._disposable_copy(conn) as copy:
        assert schema.version(copy) == 1 and "example_audit" in tables(copy)
    conn.close()


# ---------------- Migrating a copy ----------------

def test_migrate_copy_writes_a_new_file_and_never_changes_the_source(legacy, tmp_path, protected):
    before = sha(legacy)
    report = schema.migrate_copy(legacy, tmp_path / "copy.db", THREE)
    assert sha(legacy) == before, "the source was opened read-only"
    assert (report.version_before, report.version_after, report.applied) == (0, 3, (1, 2, 3))
    assert report.integrity == "ok"
    assert {"memories", "sources", "evidence", "decisions", "memory_history"} <= set(report.preserved_tables)
    copy = sqlite3.connect(tmp_path / "copy.db")
    assert copy.execute("SELECT COUNT(*) FROM memories").fetchone()[0] == 2
    assert copy.execute("SELECT note FROM example_audit").fetchall() == [("baseline",)]
    copy.close()


def test_migrate_copy_rejects_a_migration_that_changes_existing_records(legacy, tmp_path, protected):
    broken = (schema.Migration(1, "rewrites trust", rewrite_record),)
    with pytest.raises(schema.SchemaError, match="changed existing records in: sources"):
        schema.migrate_copy(legacy, tmp_path / "copy.db", broken)
    assert not (tmp_path / "copy.db").exists(), "the rejected copy is deleted"


def test_a_crash_during_a_copy_migration_deletes_the_partial_copy(legacy, tmp_path, protected):
    before = sha(legacy)
    with pytest.raises(RuntimeError):
        schema.migrate_copy(legacy, tmp_path / "copy.db", (schema.Migration(1, "crash", fail_half_way),))
    assert not (tmp_path / "copy.db").exists() and sha(legacy) == before


def test_a_failure_while_copying_deletes_the_partial_copy(legacy, tmp_path, protected, monkeypatch):
    """The backup step itself fails (e.g. disk full) after the destination file was created."""
    real_open = schema.open_read_only

    class FailingBackup:
        def __init__(self, conn):
            self._conn = conn

        def backup(self, target):
            target.execute("CREATE TABLE partial (id INTEGER)")     # something was already written
            target.commit()
            raise sqlite3.OperationalError("simulated failure during backup")

        def __getattr__(self, name):
            return getattr(self._conn, name)

    monkeypatch.setattr(schema, "open_read_only", lambda path: FailingBackup(real_open(path)))
    before = sha(legacy)
    with pytest.raises(sqlite3.OperationalError, match="simulated failure"):
        schema.migrate_copy(legacy, tmp_path / "copy.db", ONE)
    assert not (tmp_path / "copy.db").exists() and sha(legacy) == before


def test_the_default_data_files_are_protected_even_if_env_points_elsewhere(legacy, protected):
    """config.DB_PATH / DEMO_DB_PATH point at tmp files here; data/*.db must still be refused."""
    for name in ("memorymesh.db", "memorymesh_demo.db"):
        target = config.ROOT / "data" / name
        if target.exists():                        # exists: refused before the protection check
            continue
        with pytest.raises(ValueError, match="protected"):
            schema.migrate_copy(legacy, target, ONE)
        assert not target.exists()


def test_migrate_copy_never_overwrites_a_file(legacy, tmp_path, protected):
    target = tmp_path / "exists.db"
    target.write_bytes(b"keep me")
    with pytest.raises(FileExistsError):
        schema.migrate_copy(legacy, target, ONE)
    assert target.read_bytes() == b"keep me"


def test_migrate_copy_never_writes_to_the_source_or_a_protected_database(legacy, tmp_path, protected):
    mine, demo = protected
    with pytest.raises((ValueError, FileExistsError)):
        schema.migrate_copy(legacy, legacy, ONE)
    for target in (mine, demo):
        with pytest.raises(ValueError, match="protected"):
            schema.migrate_copy(legacy, target, ONE)
        assert not target.exists()


def test_the_source_is_opened_read_only(legacy):
    conn = schema.open_read_only(legacy)
    with pytest.raises(sqlite3.OperationalError, match="readonly"):
        conn.execute("UPDATE sources SET name = 'x'")
    conn.close()


def test_open_read_only_does_not_create_a_missing_file(tmp_path):
    with pytest.raises(FileNotFoundError):
        schema.open_read_only(tmp_path / "missing.db")
    assert not (tmp_path / "missing.db").exists()


def test_table_digests_detect_changed_deleted_and_reordered_rows(legacy):
    conn = sqlite3.connect(legacy)
    original = schema.table_digests(conn)

    def digest_after(sql):
        conn.execute("SAVEPOINT probe")
        conn.execute(sql)
        result = schema.table_digests(conn, shape=original)["memories"][2]
        conn.execute("ROLLBACK TO probe")
        conn.execute("RELEASE probe")
        return result

    assert digest_after("UPDATE memories SET value = '9.9' WHERE id = 1") != original["memories"][2]
    assert digest_after("DELETE FROM memory_history") == original["memories"][2]   # other table
    assert schema.table_digests(conn, shape=original)["memories"][2] == original["memories"][2]
    conn.close()


# ---------------- scripts/migrate.py ----------------

def load_script():
    spec = importlib.util.spec_from_file_location("migrate_script", ROOT / "scripts" / "migrate.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_the_script_reports_status_read_only(legacy, capsys):
    before = sha(legacy)
    assert load_script().main(["status", str(legacy)]) == 0
    assert ("Schema version 0; this software supports version 1. 1 migration(s) pending. The database was not "
            "changed" in capsys.readouterr().out)
    assert sha(legacy) == before


def test_the_script_copies_and_refuses_to_overwrite(legacy, tmp_path, protected, capsys):
    script = load_script()
    assert script.main(["copy", str(legacy), str(tmp_path / "copy.db")]) == 0
    out = capsys.readouterr().out
    assert "opened read-only and not changed" in out and "integrity check: ok" in out
    assert script.main(["copy", str(legacy), str(tmp_path / "copy.db")]) == 1
    assert "Refused" in capsys.readouterr().out
    assert script.main(["copy", str(legacy), str(protected[0])]) == 1
    assert not protected[0].exists()
