"""Run the evaluation set and save a results table to docs/evaluation_results.md.

Usage (from the project folder):
    python scripts/evaluate.py          # rule-based extractor (no AI, fully repeatable)
    python scripts/evaluate.py --llm    # real Gemini extraction (needs GEMINI_API_KEY)
"""
import sys
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from memorymesh import config, evaluation  # noqa: E402


def main():
    mode = "llm" if "--llm" in sys.argv else "rules"
    results = evaluation.run_all(mode)
    passed = sum(r["passed"] for r in results)

    lines = [f"# Evaluation results ({mode} extraction)", "",
             f"Run on {datetime.now():%Y-%m-%d %H:%M} with model {config.GEMINI_MODEL if mode == 'llm' else 'n/a'}.",
             f"**{passed} of {len(results)} cases matched the expected decision.**", "",
             "| Case | Category | Input | Expected | Actual | Pass |", "| --- | --- | --- | --- | --- | --- |"]
    for r in results:
        lines.append(f"| {r['id']} | {r['category']} | {r['input']['text']} | {r['expected']} | "
                     f"{r['actual']} | {'yes' if r['passed'] else '**NO**'} |")
        print(f"{'PASS' if r['passed'] else 'FAIL'}  {r['id']}  {r['category']:<42} "
              f"expected {r['expected']:<24} got {r['actual']}")

    out = config.ROOT / "docs" / f"evaluation_results_{mode}.md"
    out.parent.mkdir(exist_ok=True)
    out.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"\n{passed}/{len(results)} passed. Table saved to {out}")


if __name__ == "__main__":
    main()
