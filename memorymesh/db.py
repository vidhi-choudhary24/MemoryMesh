"""The SQLite database: the single source of truth for every memory.

SQLite is a database stored in one file (data/memorymesh.db). It is built into
Python, so there is nothing extra to install or run.
"""
import sqlite3
from datetime import datetime
from pathlib import Path

from . import config, schema

SCHEMA = """
CREATE TABLE IF NOT EXISTS sources (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    name        TEXT NOT NULL UNIQUE,
    trust_level TEXT NOT NULL CHECK (trust_level IN ('verified', 'normal', 'unverified')),
    created_at  TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS observations (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    text              TEXT NOT NULL,
    source_id         INTEGER NOT NULL REFERENCES sources(id),
    observed_at       TEXT NOT NULL,          -- when MemoryMesh received the text
    extraction_method TEXT,                   -- llm | rules | demo | failed
    extraction_error  TEXT
);

CREATE TABLE IF NOT EXISTS entities (
    id   INTEGER PRIMARY KEY AUTOINCREMENT,
    key  TEXT NOT NULL UNIQUE,                -- normalised name, e.g. 'server a'
    name TEXT NOT NULL                        -- display name, e.g. 'Server A'
);

CREATE TABLE IF NOT EXISTS memories (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    entity_id         INTEGER NOT NULL REFERENCES entities(id),
    attribute         TEXT NOT NULL,
    value             TEXT NOT NULL,
    scope             TEXT NOT NULL DEFAULT 'general',
    claim_type        TEXT NOT NULL,
    valid_from        TEXT,                   -- when the fact became true in the world
    valid_from_approx INTEGER NOT NULL DEFAULT 1,  -- 1 = date guessed from when it was received
    valid_to          TEXT,                   -- when it stopped being true (NULL = still true)
    status            TEXT NOT NULL CHECK (status IN
                        ('active', 'historical', 'corrected', 'pending_review', 'rejected')),
    observation_id    INTEGER NOT NULL REFERENCES observations(id),
    source_id         INTEGER NOT NULL REFERENCES sources(id),
    recorded_at       TEXT NOT NULL,          -- when MemoryMesh learned it
    superseded_at     TEXT                    -- when MemoryMesh stopped believing it
);

CREATE TABLE IF NOT EXISTS evidence (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    memory_id      INTEGER NOT NULL REFERENCES memories(id),
    source_id      INTEGER NOT NULL REFERENCES sources(id),
    observation_id INTEGER NOT NULL REFERENCES observations(id),
    added_at       TEXT NOT NULL,
    UNIQUE (memory_id, observation_id)
);

CREATE TABLE IF NOT EXISTS decisions (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    observation_id    INTEGER REFERENCES observations(id),
    memory_id         INTEGER REFERENCES memories(id),      -- the memory this decision created or changed
    related_memory_id INTEGER REFERENCES memories(id),      -- the existing memory it was compared with
    decision          TEXT NOT NULL CHECK (decision IN ('REPLACE', 'MODIFY', 'COEXIST', 'REJECT', 'REVIEW')),
    sub_type          TEXT NOT NULL,
    explanation       TEXT NOT NULL,
    decided_by        TEXT NOT NULL CHECK (decided_by IN ('rules', 'human')),
    created_at        TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS memory_history (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    memory_id   INTEGER NOT NULL REFERENCES memories(id),
    decision_id INTEGER REFERENCES decisions(id),
    change      TEXT NOT NULL,                -- created | superseded | reinforced | date_corrected | ...
    field       TEXT,
    old_value   TEXT,
    new_value   TEXT,
    changed_at  TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS llm_cache (
    key        TEXT PRIMARY KEY,
    response   TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_memories_lookup ON memories (entity_id, attribute, status);
"""


def now_iso() -> str:
    return datetime.now().isoformat(timespec="seconds")


def connect(db_path=None) -> sqlite3.Connection:
    """Open the database (creating the file and tables if needed).

    A new, empty database gets the baseline schema and every migration (schema.py). An existing database
    is never migrated here: it keeps its schema version, and schema.status() reports whether it is behind.
    The baseline statements use CREATE ... IF NOT EXISTS, so they do not change a database that already
    has those tables. A database newer than this software is refused (schema.SchemaError)."""
    path = Path(db_path or config.DB_PATH)
    if str(path) != ":memory:":
        path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), check_same_thread=False)
    try:
        conn.row_factory = sqlite3.Row          # rows behave like dictionaries: row["value"]
        conn.execute("PRAGMA foreign_keys = ON")
        schema.refuse_if_newer(conn)
        fresh = schema.is_empty(conn)
        conn.executescript(SCHEMA)
        if fresh:
            schema.migrate(conn)
    except BaseException:
        conn.close()
        raise
    return conn


def reset(conn: sqlite3.Connection) -> None:
    """Delete every memory (keeps the AI cache so demo replays need no API calls)."""
    with conn:
        for table in ("memory_history", "decisions", "evidence", "memories",
                      "entities", "observations", "sources"):
            conn.execute(f"DELETE FROM {table}")
        conn.execute("DELETE FROM sqlite_sequence WHERE name != 'llm_cache'")


# ---------- small helpers used by the rest of the code ----------

def get_or_create_source(conn, name: str, trust_level: str = "normal") -> sqlite3.Row:
    name = (name or "Unknown").strip() or "Unknown"
    row = conn.execute("SELECT * FROM sources WHERE name = ?", (name,)).fetchone()
    if row:
        return row
    conn.execute("INSERT INTO sources (name, trust_level, created_at) VALUES (?, ?, ?)",
                 (name, trust_level, now_iso()))
    return conn.execute("SELECT * FROM sources WHERE name = ?", (name,)).fetchone()


def get_or_create_entity(conn, display_name: str, key: str) -> sqlite3.Row:
    row = conn.execute("SELECT * FROM entities WHERE key = ?", (key,)).fetchone()
    if row:
        return row
    conn.execute("INSERT INTO entities (key, name) VALUES (?, ?)", (key, display_name.strip()))
    return conn.execute("SELECT * FROM entities WHERE key = ?", (key,)).fetchone()


def entity_names(conn) -> list:
    return [r["name"] for r in conn.execute("SELECT name FROM entities ORDER BY name")]


MEMORY_SELECT = """
SELECT m.*, e.name AS entity_name, s.name AS source_name, s.trust_level AS source_trust,
       o.text AS observation_text,
       (SELECT COUNT(*) FROM evidence ev WHERE ev.memory_id = m.id) AS evidence_count
FROM memories m
JOIN entities e ON e.id = m.entity_id
JOIN sources s ON s.id = m.source_id
JOIN observations o ON o.id = m.observation_id
"""


def get_memory(conn, memory_id: int):
    return conn.execute(MEMORY_SELECT + " WHERE m.id = ?", (memory_id,)).fetchone()


def memory_sources(conn, memory_id: int) -> list:
    """Every source that supports a memory (the original one plus later confirmations)."""
    rows = conn.execute(
        """SELECT DISTINCT s.name FROM evidence ev JOIN sources s ON s.id = ev.source_id
           WHERE ev.memory_id = ? ORDER BY ev.added_at""", (memory_id,)).fetchall()
    return [r["name"] for r in rows]
