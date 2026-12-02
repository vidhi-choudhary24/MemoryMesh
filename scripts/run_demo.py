"""Replay the demo in the terminal and check the 10 demo questions.

Usage (from the project folder):
    python scripts/run_demo.py            # uses the saved claims (no AI needed)
    python scripts/run_demo.py --live     # sends each sentence through the AI extractor
    python scripts/run_demo.py --rules    # sends each sentence through the rule-based extractor
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from memorymesh import db, demo  # noqa: E402


def main():
    live = "--live" in sys.argv
    rules = "--rules" in sys.argv
    conn = db.connect()
    mode = "rules" if rules else ("llm" if live else None)
    results = demo.replay(conn, use_saved_claims=not (live or rules), mode=mode)

    print("\n=== EVENTS ===")
    ok_events = 0
    for event, report in results:
        if report.error:
            print(f"[{event['step']:>2}] ERROR: {report.error}")
            continue
        got = ", ".join(f"{o.decision.decision}/{o.decision.sub_type}" for o in report.outcomes)
        passed = got == event["expected"]
        ok_events += passed
        print(f"[{event['step']:>2}] {'PASS' if passed else 'FAIL'}  {got:<28} expected {event['expected']:<26} "
              f"| {event['text'][:60]}")
        if report.warning:
            print(f"      warning: {report.warning}")

    print("\n=== QUESTIONS ===")
    ok_questions = 0
    for question, answer, passed, problems in demo.check_questions(conn):
        ok_questions += passed
        print(f"{'PASS' if passed else 'FAIL'}  {question}")
        for line in answer.text.splitlines():
            print(f"      {line}")
        for p in problems:
            print(f"      !! {p}")

    print(f"\nEvents: {ok_events}/{len(results)} expected decisions. "
          f"Questions: {ok_questions}/{len(demo.load_questions())} correct.")


if __name__ == "__main__":
    main()
