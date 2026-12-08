"""Versioned schema migrations. Opening an existing database never changes its schema.

The schema version is SQLite's own `PRAGMA user_version` (an integer in the file header).

    version 0    the baseline schema in db.SCHEMA. Every database made before versioning existed
                 has version 0, so the two existing databases need no change to be recognised.
    version N    the baseline plus migrations 1..N, applied in order.

Rules
  * A brand-new (empty) database is created at the latest version (db.connect does this).
  * An existing database is NEVER migrated automatically. db.connect opens it as it is; status() says
    whether it is behind, and only migrate() (called by scripts/migrate.py on a copy) changes it.
  * A database with a version newer than this software is refused: older code could misread or damage it.
  * Each migration runs in one transaction together with its user_version update, so a migration that
    fails part-way leaves the database exactly as it was (SQLite DDL and the header are transactional).

A migration's `apply(conn)` must use conn.execute() only, never conn.executescript(): executescript
commits the open transaction first, which would break the all-or-nothing guarantee.

Migrations
  1  review_deferrals (Stage 4D-4, "Review later"): an append-only table of deferred revalidations. It is
     created only by this migration, never by db.SCHEMA (db.connect runs db.SCHEMA on every open, so a table
     added there would appear in every existing database). A database at version 0 simply does not have it;
     memorymesh/review_later.py then says the feature is unavailable and writes nothing.
"""
import hashlib
import sqlite3
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Sequence

BASELINE_VERSION = 0


@dataclass(frozen=True)
class Migration:
    version: int                                   # the version the database has after this migration
    description: str
    apply: Callable[[sqlite3.Connection], None]


REVIEW_DEFERRALS = "review_deferrals"

# Migration 1. Every statement is a plain conn.execute() (see the rules above). Append-only is enforced by the
# database itself: UPDATE and DELETE are refused by triggers, a 'reopened' row must name a 'deferred' row of the
# same memory, and a deferral can be reopened at most once (partial unique index).
_REVIEW_DEFERRALS_SQL = (
    """CREATE TABLE review_deferrals (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    memory_id     INTEGER NOT NULL REFERENCES memories(id),
    event         TEXT NOT NULL CHECK (event IN ('deferred', 'reopened')),
    deferral_id   INTEGER REFERENCES review_deferrals(id),   -- 'reopened' only: the deferral it ends
    fingerprint   TEXT NOT NULL CHECK (length(fingerprint) = 64),  -- sha256 of `flags`
    flags         TEXT NOT NULL,            -- canonical JSON of the flag structure the deferral covers
    reason        TEXT,                     -- optional ('deferred' only)
    review_after  TEXT,                     -- optional YYYY-MM-DD ('deferred' only)
    history_mark  INTEGER NOT NULL,         -- MAX(memory_history.id) when written
    evidence_mark INTEGER NOT NULL,         -- MAX(evidence.id) when written
    decision_mark INTEGER NOT NULL,         -- MAX(decisions.id) when written
    created_at    TEXT NOT NULL,
    CHECK ((event = 'deferred' AND deferral_id IS NULL)
        OR (event = 'reopened' AND deferral_id IS NOT NULL AND reason IS NULL AND review_after IS NULL))
)""",
    "CREATE INDEX idx_review_deferrals_memory ON review_deferrals (memory_id, id)",
    "CREATE UNIQUE INDEX idx_review_deferrals_reopened ON review_deferrals (deferral_id) "
    "WHERE deferral_id IS NOT NULL",
    """CREATE TRIGGER review_deferrals_reopen_matches BEFORE INSERT ON review_deferrals
WHEN NEW.event = 'reopened' AND NOT EXISTS (
    SELECT 1 FROM review_deferrals d WHERE d.id = NEW.deferral_id AND d.event = 'deferred'
                                       AND d.memory_id = NEW.memory_id)
BEGIN SELECT RAISE(ABORT, 'review_deferrals: a reopening must name a deferral of the same memory'); END""",
    """CREATE TRIGGER review_deferrals_no_update BEFORE UPDATE ON review_deferrals
BEGIN SELECT RAISE(ABORT, 'review_deferrals is append-only'); END""",
    """CREATE TRIGGER review_deferrals_no_delete BEFORE DELETE ON review_deferrals
BEGIN SELECT RAISE(ABORT, 'review_deferrals is append-only'); END""",
)


def _create_review_deferrals(conn) -> None:
    for statement in _REVIEW_DEFERRALS_SQL:
        conn.execute(statement)


# Ordered and contiguous: versions 1, 2, 3, ...
MIGRATIONS: tuple = (
    Migration(1, "review_deferrals: append-only 'Review later' records (Stage 4D-4)", _create_review_deferrals),
)

CURRENT, BEHIND, NEWER = "current", "needs_migration", "newer_than_software"


class SchemaError(RuntimeError):
    """The database cannot be used safely by this version of MemoryMesh."""


@dataclass(frozen=True)
class SchemaStatus:
    version: int                                   # the database's version
    latest: int                                    # the newest version this software knows
    state: str                                     # CURRENT, BEHIND or NEWER
    pending: tuple                                 # descriptions of the migrations not yet applied

    @property
    def message(self) -> str:
        if self.state == CURRENT:
            return f"Schema version {self.version} (up to date)."
        if self.state == BEHIND:
            return (f"Schema version {self.version}; this software supports version {self.latest}. "
                    f"{len(self.pending)} migration(s) pending. The database was not changed: migrate a "
                    "copy with scripts/migrate.py.")
        return (f"Schema version {self.version} is newer than this software (version {self.latest}). "
                "Use a newer MemoryMesh to open it.")


def _resolve(migrations):
    """None means this software's own MIGRATIONS (looked up at call time, not when the module loads)."""
    return MIGRATIONS if migrations is None else tuple(migrations)


def check_migrations(migrations: Sequence[Migration] = None) -> None:
    """Migrations must be numbered 1, 2, 3, ... with no gap or repeat (a programming error otherwise)."""
    migrations = _resolve(migrations)
    expected = list(range(BASELINE_VERSION + 1, BASELINE_VERSION + 1 + len(migrations)))
    if [m.version for m in migrations] != expected:
        raise ValueError(f"Migrations must be numbered {expected}, got {[m.version for m in migrations]}.")


def latest_version(migrations: Sequence[Migration] = None) -> int:
    migrations = _resolve(migrations)
    check_migrations(migrations)
    return migrations[-1].version if migrations else BASELINE_VERSION


def version(conn) -> int:
    return conn.execute("PRAGMA user_version").fetchone()[0]


def is_empty(conn) -> bool:
    """True when the database has no tables (a file that was just created, or ':memory:')."""
    return conn.execute("SELECT COUNT(*) FROM sqlite_master WHERE type = 'table'").fetchone()[0] == 0


def status(conn, migrations: Sequence[Migration] = None) -> SchemaStatus:
    """Read-only: where this database stands."""
    migrations = _resolve(migrations)
    latest, current = latest_version(migrations), version(conn)
    if current == latest:
        return SchemaStatus(current, latest, CURRENT, ())
    if current < latest:
        pending = tuple(f"{m.version}: {m.description}" for m in migrations if m.version > current)
        return SchemaStatus(current, latest, BEHIND, pending)
    return SchemaStatus(current, latest, NEWER, ())


def refuse_if_newer(conn, migrations: Sequence[Migration] = None) -> None:
    state = status(conn, migrations)
    if state.state == NEWER:
        raise SchemaError(state.message)


def migrate(conn, migrations: Sequence[Migration] = None) -> list:
    """Apply every pending migration in order, each in its own transaction. Returns the versions applied.

    Only for a brand-new database (db.connect) or an explicit copy (scripts/migrate.py)."""
    migrations = _resolve(migrations)
    refuse_if_newer(conn, migrations)
    applied = []
    for migration in migrations:
        if migration.version <= version(conn):
            continue
        if conn.in_transaction:                    # never fold someone else's open transaction into ours
            raise SchemaError("A transaction is already open; commit or roll it back before migrating.")
        conn.execute("BEGIN IMMEDIATE")
        try:
            migration.apply(conn)
            conn.execute(f"PRAGMA user_version = {int(migration.version)}")
            conn.execute("COMMIT")
        except BaseException:
            conn.execute("ROLLBACK")
            raise
        applied.append(migration.version)
    return applied


# ---------------- Migrating a copy (scripts/migrate.py) ----------------

def open_read_only(path) -> sqlite3.Connection:
    """Open an existing database file so that nothing can be written to it (SQLite read-only mode)."""
    path = Path(path)
    if not path.is_file():
        raise FileNotFoundError(f"No database file at {path}.")
    conn = sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    return conn


def _quote(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def _digest(conn, table: str, columns: Sequence[str], max_rowid) -> str:
    digest = hashlib.sha256()
    if max_rowid is not None:
        cols = ", ".join(_quote(c) for c in columns)
        for row in conn.execute(f"SELECT rowid, {cols} FROM {_quote(table)} WHERE rowid <= ? ORDER BY rowid",
                                (max_rowid,)):
            digest.update(repr(tuple(row)).encode("utf-8"))
    return digest.hexdigest()


def table_digests(conn, shape: dict = None) -> dict:
    """{table: (columns, max_rowid, sha256)} for every table: a fingerprint of every existing record.

    With `shape` (the result for the original database), the same columns and rows are fingerprinted
    again, so a migration that adds columns, tables or new rows still proves every original record is
    unchanged, while a changed, deleted or reordered original row changes the fingerprint."""
    result = {}
    if shape is None:
        names = [r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table' "
                                            "AND name NOT LIKE 'sqlite_%' ORDER BY name")]
        for name in names:
            columns = tuple(r[1] for r in conn.execute(f"PRAGMA table_info({_quote(name)})"))
            max_rowid = conn.execute(f"SELECT MAX(rowid) FROM {_quote(name)}").fetchone()[0]
            result[name] = (columns, max_rowid, _digest(conn, name, columns, max_rowid))
        return result
    for name, (columns, max_rowid, _) in shape.items():
        try:
            result[name] = (columns, max_rowid, _digest(conn, name, columns, max_rowid))
        except sqlite3.OperationalError:           # the table or a column no longer exists
            result[name] = (columns, max_rowid, None)
    return result


@dataclass(frozen=True)
class CopyReport:
    source: str
    destination: str
    version_before: int
    version_after: int
    applied: tuple
    preserved_tables: tuple                        # every table of the source, unchanged row for row
    integrity: str                                 # PRAGMA integrity_check of the copy


def _same_file(a: Path, b: Path) -> bool:
    return a.resolve() == b.resolve()


def migrate_copy(source, destination, migrations: Sequence[Migration] = None,
                 protected: Sequence = None) -> CopyReport:
    """Copy `source` to the new file `destination`, migrate the copy and verify it.

    The source is opened read-only. The destination must not exist yet and must not be the source or a
    protected database (by default your memory and the demo database), so this can never change either.
    If anything fails, the partial copy is deleted and the error is raised."""
    migrations = _resolve(migrations)
    source, destination = Path(source), Path(destination)
    if protected is None:
        from . import config
        # The configured paths (.env) and the default files, so .env can never unprotect the originals.
        protected = (config.DB_PATH, config.DEMO_DB_PATH,
                     config.ROOT / "data" / "memorymesh.db", config.ROOT / "data" / "memorymesh_demo.db")
    if destination.exists():
        raise FileExistsError(f"{destination} already exists; choose a new file name.")
    if _same_file(source, destination) or any(_same_file(destination, Path(p)) for p in protected):
        raise ValueError(f"Refusing to write to {destination}: it is the source or a protected database.")

    original = open_read_only(source)
    try:
        refuse_if_newer(original, migrations)
        before, version_before = table_digests(original), version(original)
    except BaseException:
        original.close()
        raise

    # From here on the destination may exist: any failure (in the copy, the migration or the checks)
    # deletes it, so a partial copy is never left behind.
    try:
        try:
            copy = sqlite3.connect(str(destination))
            try:
                original.backup(copy)              # a page-for-page copy, user_version included
            finally:
                copy.close()
        finally:
            original.close()

        copy = sqlite3.connect(str(destination))
        try:
            copy.execute("PRAGMA foreign_keys = ON")
            applied = migrate(copy, migrations)
            after = table_digests(copy, shape=before)
            changed = sorted(name for name in before if after[name][2] != before[name][2])
            if changed:
                raise SchemaError(f"The migration changed existing records in: {', '.join(changed)}.")
            integrity = copy.execute("PRAGMA integrity_check").fetchone()[0]
            if integrity != "ok":
                raise SchemaError(f"The migrated copy failed SQLite's integrity check: {integrity}")
            report = CopyReport(str(source), str(destination), version_before, version(copy), tuple(applied),
                                tuple(sorted(before)), integrity)
        finally:
            copy.close()
    except BaseException:
        destination.unlink(missing_ok=True)
        raise
    return report
