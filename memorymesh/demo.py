"""Load and replay the scripted demo, so it gives the same result every time.

The demo always runs in its own database (config.DEMO_DB_PATH) or in memory.
replay() refuses to wipe any other database, so it can never erase your real memories.
"""
import json
from pathlib import Path

from . import config, db
from .memory import ingest
from .retrieval import ask

DEMO_DIR = config.ROOT / "demo"


class UnsafeDemoTarget(Exception):
    """Raised when a demo replay is pointed at a database that is not the demo database."""


def connect_demo():
    """Open (or create) the separate demo database."""
    return db.connect(config.DEMO_DB_PATH)


def database_file(conn) -> str:
    """The file behind a connection, or '' for an in-memory database."""
    for row in conn.execute("PRAGMA database_list"):
        if row["name"] == "main":
            return row["file"] or ""
    return ""


def _same_file(a, b) -> bool:
    return str(b) != ":memory:" and Path(a).resolve() == Path(b).resolve()


def check_safe_target(conn) -> None:
    """Allow only an in-memory database or the demo database file."""
    path = database_file(conn)
    if not path:
        return
    if _same_file(path, config.DB_PATH):
        raise UnsafeDemoTarget(f"Refusing to replay the demo into your real database ({path}).")
    if not _same_file(path, config.DEMO_DB_PATH):
        raise UnsafeDemoTarget(f"Refusing to replay the demo into {path}: it is not the demo database "
                               f"({config.DEMO_DB_PATH}).")


def load_events() -> list:
    return json.loads((DEMO_DIR / "demo_events.json").read_text(encoding="utf-8"))


def load_questions() -> list:
    return json.loads((DEMO_DIR / "demo_questions.json").read_text(encoding="utf-8"))


def load_dependency_questions() -> list:
    """Example questions for the Dependency workspace (Ask about dependencies), written for the guided example in
    its Act 2 state, with what each answer must and must not contain."""
    return json.loads((DEMO_DIR / "dependency_questions.json").read_text(encoding="utf-8"))


def run_event(conn, event: dict, use_saved_claims: bool = True, mode: str = None):
    """Ingest one demo event.

    use_saved_claims=True uses the claims stored in demo_events.json, so the demo never
    depends on the AI being online. False sends the text through the real extractor.
    """
    return ingest(conn, event["text"], source_name=event["source"], trust_level=event["trust"],
                  observed_at=event["observed_at"],
                  demo_claims=event["claims"] if use_saved_claims else None, mode=mode)


def replay(conn, use_saved_claims: bool = True, mode: str = None) -> list:
    """Wipe the DEMO database and replay every demo event. Returns (event, report) pairs.

    Raises UnsafeDemoTarget (before anything is deleted) if conn is not the demo database.
    """
    check_safe_target(conn)
    db.reset(conn)
    return [(event, run_event(conn, event, use_saved_claims, mode)) for event in load_events()]


def check_questions(conn) -> list:
    """Ask every demo question and check the answer. Returns (question, answer, passed, problems)."""
    results = []
    for item in load_questions():
        answer = ask(conn, item["question"])
        problems = [f"missing '{s}'" for s in item["must_contain"] if s.lower() not in answer.text.lower()]
        problems += [f"should not contain '{s}'" for s in item["must_not_contain"]
                     if s.lower() in answer.text.lower()]
        results.append((item["question"], answer, not problems, problems))
    return results
