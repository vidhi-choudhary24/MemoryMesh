"""Run the hand-checked evaluation cases in demo/eval_cases.json.

Each case starts from an empty in-memory database, stores the setup sentences,
then sends the input sentence and compares the decision with the expected one.
"""
import json
from unittest import mock

from . import config, db
from .memory import ingest, resolve_review

CASES_FILE = config.ROOT / "demo" / "eval_cases.json"


def load_cases() -> list:
    return json.loads(CASES_FILE.read_text(encoding="utf-8"))


def run_case(case: dict, mode: str = "rules") -> str:
    conn = db.connect(":memory:")
    for item in case["setup"]:
        ingest(conn, item["text"], item.get("source", "Ops Wiki"), item.get("trust", "verified"),
               observed_at=item.get("observed_at", "2026-06-01"), mode=mode)
    data = case["input"]
    args = dict(source_name=data.get("source", "SRE Lead"), trust_level=data.get("trust", "normal"),
                observed_at=data.get("observed_at", "2026-06-10"))

    if data.get("mode") == "llm_no_key":
        before = conn.execute("SELECT COUNT(*), GROUP_CONCAT(status) FROM memories").fetchone()
        with mock.patch.object(config, "GEMINI_API_KEY", ""):
            report = ingest(conn, data["text"], mode="llm", **args)
        after = conn.execute("SELECT COUNT(*), GROUP_CONCAT(status) FROM memories").fetchone()
        if report.error and tuple(before) == tuple(after):
            return "ERROR/memory_unchanged"
        return "ERROR/memory_changed" if report.error else "NO_ERROR"

    report = ingest(conn, data["text"], mode=mode, **args)
    if report.error:
        return f"ERROR/{report.error[:40]}"
    if data.get("review"):
        decision = resolve_review(conn, report.outcomes[0].memory_id, data["review"])
        return f"{decision.decision}/{decision.sub_type}"
    return ", ".join(f"{o.decision.decision}/{o.decision.sub_type}" for o in report.outcomes)


def run_all(mode: str = "rules") -> list:
    results = []
    for case in load_cases():
        try:
            actual = run_case(case, mode)
        except Exception as exc:   # a crash counts as a failure, not a stopped evaluation
            actual = f"CRASH/{exc.__class__.__name__}: {exc}"
        results.append({**case, "actual": actual, "passed": actual == case["expected"]})
    return results
