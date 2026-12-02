"""Load and replay the scripted demo, so it gives the same result every time."""
import json

from . import config, db
from .memory import ingest
from .retrieval import ask

DEMO_DIR = config.ROOT / "demo"


def load_events() -> list:
    return json.loads((DEMO_DIR / "demo_events.json").read_text(encoding="utf-8"))


def load_questions() -> list:
    return json.loads((DEMO_DIR / "demo_questions.json").read_text(encoding="utf-8"))


def run_event(conn, event: dict, use_saved_claims: bool = True, mode: str = None):
    """Ingest one demo event.

    use_saved_claims=True uses the claims stored in demo_events.json, so the demo never
    depends on the AI being online. False sends the text through the real extractor.
    """
    return ingest(conn, event["text"], source_name=event["source"], trust_level=event["trust"],
                  observed_at=event["observed_at"],
                  demo_claims=event["claims"] if use_saved_claims else None, mode=mode)


def replay(conn, use_saved_claims: bool = True, mode: str = None) -> list:
    """Wipe memory and replay every demo event. Returns (event, report) pairs."""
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
