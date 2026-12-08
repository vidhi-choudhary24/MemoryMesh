# MemoryMesh performance benchmark

The method and the measured results of MemoryMesh's offline performance benchmark, kept here from
earlier versions of the README. The figures are copied from the saved run and are not recomputed. For
what these numbers do and do not show, see also [LIMITATIONS.md](LIMITATIONS.md), section 3.

> **Historical measurement, not a benchmark of the current code.** The figures below were measured on
> **5 December 2026**, against commit `861f0bc` **with uncommitted changes** (the working tree at that
> time). The implementation and the interface changed after that run, and the benchmark has not been
> re-run since, so these figures describe the code as it was then. They are kept unchanged as a
> historical record; nothing below has been recomputed.

```powershell
python scripts\benchmark.py            # 100 and 1,000 notes, 30 timed trials per operation
python scripts\benchmark.py --quick    # a fast smoke run (40 notes, 5 trials)
```

The run reported below is kept as
[`benchmarks/results/benchmark-20261205T083123Z-861f0bc-dirty.json`](../benchmarks/results/benchmark-20261205T083123Z-861f0bc-dirty.json)
(the full result: settings, environment, dataset sizes and every statistic), with the script's printed
table next to it (`.txt`). Results are never edited by hand.

**Method** (`memorymesh/benchmark.py`). A fixed seed generates the same notes every time: servers and
apps with Python versions per environment, database hosts, structured dependencies (some chained over
several hops), and later upgrades, confirmations, conflicts and unverified claims, so all five decisions
occur. The notes go through the real `ingest()` with the rule-based extractor into an **in-memory**
database. Each operation (preview, ingest, the decision engine, the four question types, dependency
impact, support labels, the graph) runs through the same functions the app uses: one first call on a
fresh copy, 3 untimed warm-up calls, then 30 timed calls (operations that write get a fresh copy per
call, made outside the timing). Peak Python allocation is measured separately with `tracemalloc`. p95
is reported only with at least 20 trials and p99 only with at least 100. During the run the AI key is
disabled and every outbound connection is blocked and counted; the run is marked invalid if any is
attempted. Your memory and demo databases are never opened. Results are written as JSON to a new file
in `benchmarks\results\` (never overwritten).

**Measured on 2026-12-05 08:31 UTC** (one run with the default settings: seed 2026, 30 timed trials,
3 warm-ups, 5 cold starts; Windows 11, Intel laptop CPU with 8 logical CPUs, Python 3.12.10, SQLite
3.49.1; the uncommitted working tree based on commit `861f0bc`). Median and p95 of 30 warm calls, in
milliseconds:

| Operation | 100 notes (97 memories) median / p95 | 1,000 notes (946 memories) median / p95 |
| --- | --- | --- |
| Memory Impact Preview of a note | 3.6 / 5.2 | 28.3 / 33.2 |
| `ingest()` of a note | 0.8 / 0.9 | 1.5 / 1.8 |
| `ingest()` of a structured dependency | 0.6 / 0.7 | 1.0 / 1.6 |
| Decision engine alone | 0.02 / 0.02 | 0.02 / 0.02 |
| Question: current value | 0.8 / 0.9 | 6.9 / 8.7 |
| Question: as of a date | 0.8 / 0.8 | 7.2 / 10.0 |
| Question: history | 1.1 / 1.3 | 7.1 / 8.4 |
| Question: known at a date | 1.1 / 1.4 | 28.9 / 30.1 |
| Dependency impact (`find_impacts`) | 0.5 / 0.6 | 9.9 / 12.3 |
| Support labels for every active memory, with impact | 5.2 / 6.0 | 147.9 / 223.6 |
| Graph build + render | 1.9 / 2.5 | 26.6 / 74.2 |

Building the 1,000-note database took 0.95 s (0.95 ms per note). Importing the core modules in a new
Python process took a median of 0.72 s over 5 runs. Provider calls attempted: **0**; provider tokens
used: **0** (rules-only; no token estimate is made).

**Reading these numbers.** They are offline, in-process measurements of the rules-only pipeline on one
laptop: no browser, no network and no AI. They depend strongly on the machine's load: an earlier run
on the same laptop the same day, with other work running, was about 2–3 times slower. They are not a
comparison with other systems. Support labels for *every* memory grow faster than the memory does
(about 28 times slower for about 10 times as many memories); the app computes them only for the
memories an answer or Evidence panel shows, while dependency impact is worked out for the whole
memory each time. Adaptive source reliability and a tamper-evident audit log are not implemented, and
the benchmark reports them as such.
