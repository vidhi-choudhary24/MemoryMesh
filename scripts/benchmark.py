"""Measure MemoryMesh's performance on deterministic, isolated in-memory databases.

Usage (from the project folder):
    python scripts/benchmark.py                          # 100 and 1,000 notes, 30 trials (p95 reported)
    python scripts/benchmark.py --sizes 100 1000 10000 --trials 100    # adds p99 (needs >= 100 trials)
    python scripts/benchmark.py --quick                  # a fast smoke run: 40 notes, 5 trials

Results are printed as a table and written as JSON to benchmarks/results/ (a new file named after the
time and commit; an existing file is never overwritten), or to --output.

Your memory and the demo database are never opened: every database is in memory. The AI is disabled and
outbound network access is blocked during the run; the JSON records that no provider call was attempted.
See memorymesh/benchmark.py for exactly what is measured and how.
"""
import argparse
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

# Before anything reads the settings: no AI key, rules only, and no configured database file.
os.environ["GEMINI_API_KEY"] = "paste-disabled"
os.environ["EXTRACTION_MODE"] = "rules"
os.environ["MEMORYMESH_DB"] = ":memory:"
os.environ["MEMORYMESH_DEMO_DB"] = ":memory:"

from memorymesh import benchmark  # noqa: E402

RESULTS = ROOT / "benchmarks" / "results"


def default_output(result: dict) -> Path:
    stamp = result["started_utc"].replace(":", "").replace("-", "").replace("+0000", "Z")
    commit = (result["environment"]["git_commit"] or "nogit")[:7]
    dirty = "-dirty" if result["environment"]["git_uncommitted_changes"] else ""
    return RESULTS / f"benchmark-{stamp}-{commit}{dirty}.json"


def write_new(path: Path, result: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "x", encoding="utf-8") as handle:          # 'x': never overwrite
        json.dump(result, handle, indent=2, sort_keys=True)
        handle.write("\n")


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--sizes", type=int, nargs="+", default=list(benchmark.DEFAULT_SIZES),
                        help="numbers of notes to ingest, one database per size")
    parser.add_argument("--trials", type=int, default=30, help="timed calls per operation")
    parser.add_argument("--warmup", type=int, default=3, help="untimed calls before the timed ones")
    parser.add_argument("--seed", type=int, default=benchmark.DEFAULT_SEED)
    parser.add_argument("--cold-start-runs", type=int, default=5, help="new Python processes to time (0 = skip)")
    parser.add_argument("--quick", action="store_true", help="40 notes, 5 trials, 1 warm-up, 2 cold starts")
    parser.add_argument("--output", type=Path, help="JSON file to create (must not exist)")
    args = parser.parse_args(argv)
    if args.quick:
        args.sizes, args.trials, args.warmup, args.cold_start_runs = [40], 5, 1, 2
    if any(size < 1 for size in args.sizes) or args.trials < 1 or args.warmup < 0:
        parser.error("sizes and trials must be at least 1, warmup at least 0")

    result = benchmark.run(args.sizes, args.trials, args.warmup, args.seed, args.cold_start_runs,
                           progress=lambda message: print(f"  ... {message}", file=sys.stderr, flush=True))
    output = args.output or default_output(result)
    try:
        write_new(output, result)
    except FileExistsError:
        print(f"Refused: {output} already exists; nothing was overwritten.", file=sys.stderr)
        return 1
    print(benchmark.table(result))
    print(f"\nJSON written to {output}")
    if not result["valid"]:
        print("INVALID RUN: a network connection was attempted.", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
