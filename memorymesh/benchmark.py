"""Reproducible performance measurements on deterministic, isolated databases. Never opens your memory
or the demo database, never uses the AI and blocks every outbound connection while it runs.

How a run works (scripts/benchmark.py is the command line):
  1. generate_notes(n, seed) makes the same n notes for the same seed: servers with Python versions in
     production and staging and a database host; apps with a Python version and a structured dependency
     on a server (sometimes on another app, so chains are several hops long); and, a day later, upgrades
     (REPLACE), confirmations (MODIFY), conflicting hosts (REVIEW) and unverified claims (REJECT). Now and
     then an earlier server is upgraded again later, so changes reach apps through several hops.
  2. The notes are ingested, through the real ingest() with rules extraction, into a new in-memory
     database. Its size and row counts are recorded.
  3. Each operation is timed: one first call on a fresh copy of that database ("first call"), then
     `warmup` untimed and `trials` timed calls ("warm"). An operation that writes (ingest) gets a fresh
     copy for every call, made outside the timed section, so every trial sees the same database.
  4. Peak Python memory allocated by one call of each operation is measured separately with tracemalloc
     (it slows code down, so it never overlaps the timings). SQLite's own C allocations are not included.
  5. Process cold start (importing MemoryMesh in a new Python process) is timed in subprocesses.

Statistics: median and mean always; p95 only with at least 20 trials and p99 only with at least 100
(nearest-rank percentiles), because a tail percentile from fewer samples is just the maximum.
Timings come from time.perf_counter_ns and are reported in milliseconds.

Token accounting: in rules-only operation no AI provider is contacted, so actual provider token usage is
zero. That is enforced, not assumed: the AI key is disabled and requests/socket connections are blocked
and counted during the run; the run is reported invalid if any was attempted. No token count is
estimated locally: there is no offline tokenizer for the Gemini models.
"""
import contextlib
import copy as copy_module
import math
import os
import platform
import random
import socket
import sqlite3
import statistics
import subprocess
import sys
import time
import tracemalloc
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from importlib import metadata
from pathlib import Path
from typing import Any, Callable, Optional

import requests

from . import __version__, config, db, dependency_form, llm
from . import memory as memory_module
from . import preview as preview_module
from .confidence import assess_many
from .dependency_impact import find_impacts, revalidation_reasons
from .graph import build_graph, to_dot
from .retrieval import ask

FORMAT = "memorymesh-benchmark/1"
DEFAULT_SEED = 2026
DEFAULT_SIZES = (100, 1000)
P95_MIN_TRIALS, P99_MIN_TRIALS = 20, 100
ROOT = Path(__file__).resolve().parent.parent

# Capabilities in the measurement plan that do not exist yet: reported as such, never as a number.
NOT_IMPLEMENTED = {
    "source_reliability_update": "Adaptive source reliability is not implemented yet.",
    "audit_event_write": "The tamper-evident audit log is not implemented yet.",
    "audit_chain_verify": "The tamper-evident audit log is not implemented yet.",
}


# ---------------- Statistics ----------------

def percentile(sorted_values: list, p: float) -> float:
    """Nearest-rank percentile of an ascending list: the smallest value with at least p% at or below it."""
    if not sorted_values:
        raise ValueError("No values.")
    rank = max(1, math.ceil(p / 100 * len(sorted_values)))
    return sorted_values[rank - 1]


def summarize(samples_ns: list) -> dict:
    """Milliseconds. p95/p99 are None when there are too few samples for them to mean anything."""
    if not samples_ns:
        raise ValueError("No samples.")
    ms = sorted(s / 1e6 for s in samples_ns)
    n = len(ms)
    r = lambda v: None if v is None else round(v, 4)  # noqa: E731
    return {
        "n": n,
        "min_ms": r(ms[0]),
        "median_ms": r(statistics.median(ms)),
        "mean_ms": r(statistics.fmean(ms)),
        "stdev_ms": r(statistics.stdev(ms)) if n > 1 else None,
        "p95_ms": r(percentile(ms, 95)) if n >= P95_MIN_TRIALS else None,
        "p99_ms": r(percentile(ms, 99)) if n >= P99_MIN_TRIALS else None,
        "max_ms": r(ms[-1]),
    }


# ---------------- Deterministic dataset ----------------

@dataclass(frozen=True)
class Note:
    text: str
    source: str
    trust: str
    observed_at: str
    claims: Optional[tuple] = None               # a structured dependency claim, or None for a typed note

    def ingest(self, conn):
        if self.claims is None:
            return memory_module.ingest(conn, self.text, self.source, self.trust, self.observed_at, mode="rules")
        return memory_module.ingest(conn, self.text, self.source, self.trust, self.observed_at,
                                    demo_claims=[dict(c) for c in self.claims], claims_method="structured",
                                    signal_text="")


def _dependency(dependent: str, upstream: str, at: str) -> Note:
    claim = {"entity": dependent, "attribute": "depends_on_python_version", "value": upstream,
             "scope": "production", "valid_from": None, "claim_type": "statement"}
    return Note(dependency_form.sentence(dependent, upstream, "depends_on_python_version", "production"),
                "Platform Team", "verified", at, (claim,))


def generate_notes(n_notes: int, seed: int = DEFAULT_SEED) -> list:
    """Exactly n_notes notes; the same (n_notes, seed) always gives the same list.

    Each block is one server and one app over two days, starting on 2010-01-01, so every date is in the
    past and later blocks never share a day with earlier ones."""
    if n_notes < 1:
        raise ValueError("n_notes must be at least 1.")
    rng = random.Random(seed)
    notes, block = [], 0
    root = {}                                      # app -> the server at the start of its dependency chain
    start = datetime(2010, 1, 1, 9, 0, 0)
    while len(notes) < n_notes:
        day0 = start + timedelta(days=2 * block)
        day1 = day0 + timedelta(days=1)
        at = lambda day, minute: (day + timedelta(minutes=minute)).isoformat(timespec="seconds")  # noqa: E731
        server, app = f"Server {block + 1}", f"App {block + 1}"
        version = rng.choice(("3.9", "3.10", "3.11"))
        notes += [
            Note(f"{server} uses Python {version} in production.", "Ops Wiki", "verified", at(day0, 0)),
            Note(f"{server} still uses Python 3.8 in staging.", "Ops Wiki", "verified", at(day0, 1)),
            Note(f"{server}'s database host is db-{block % 50 + 1:02d}.", "Ops Wiki", "verified", at(day0, 2)),
            Note(f"{app} uses Python {version} in production.", "Team Chat", "normal", at(day0, 3)),
        ]
        upstream = f"App {block}" if block and rng.random() < 0.3 else server     # some multi-hop chains
        root[app] = root[upstream] if upstream in root else server
        notes.append(_dependency(app, upstream, at(day0, 4)))
        if rng.random() < 0.5:
            notes.append(Note(f"{server} was upgraded to Python 3.12 in production.", "SRE Lead", "normal",
                              at(day1, 0)))
        elif rng.random() < 0.6:
            notes.append(Note(f"Config scan: {server} runs Python {version} in production.", "Config Scanner",
                              "verified", at(day1, 0)))
        if rng.random() < 0.1:
            notes.append(Note(f"{server}'s database host is db-{block % 50 + 51:02d}.", "Network Wiki", "normal",
                              at(day1, 1)))
        if rng.random() < 0.05:
            notes.append(Note(f"{server} uses Python 2.7 in production.", "Unknown Forum", "unverified",
                              at(day1, 2)))
        # A late upgrade of an earlier server, after this block's app was recorded: when the app is at the
        # end of a chain, the upgrade of the chain's first server reaches it through several hops.
        in_chain = root[app] != server
        if (in_chain and rng.random() < 0.5) or (block >= 2 and rng.random() < 0.1):
            target = root[app] if in_chain else f"Server {rng.randint(1, block)}"
            notes.append(Note(f"{target} was upgraded to Python 3.13 in production.", "SRE Lead", "normal",
                              at(day1, 3)))
        block += 1
    return notes[:n_notes]


def build_database(notes: list) -> sqlite3.Connection:
    conn = db.connect(":memory:")
    for note in notes:
        note.ingest(conn)
    return conn


def fresh_copy(conn) -> sqlite3.Connection:
    """A new in-memory database with the same content (SQLite backup API)."""
    target = sqlite3.connect(":memory:", check_same_thread=False)
    conn.backup(target)
    target.row_factory = sqlite3.Row
    target.execute("PRAGMA foreign_keys = ON")
    return target


def describe_database(conn) -> dict:
    rows = {t: conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
            for t in ("sources", "observations", "entities", "memories", "evidence", "decisions",
                      "memory_history")}
    statuses = dict(conn.execute("SELECT status, COUNT(*) FROM memories GROUP BY status").fetchall())
    page_count = conn.execute("PRAGMA page_count").fetchone()[0]
    page_size = conn.execute("PRAGMA page_size").fetchone()[0]
    return {"rows": rows, "memories_by_status": statuses, "database_bytes": page_count * page_size}


# ---------------- Operations ----------------

@dataclass
class Operation:
    name: str
    description: str
    run: Callable[[sqlite3.Connection, Any], Any]          # run(conn, context)
    prepare: Callable[[sqlite3.Connection], Any] = lambda conn: None   # untimed, once per connection
    writes: bool = False                                    # True: every call gets its own fresh copy


def _probe(conn) -> tuple:
    """(server name, a date inside its earlier production period) for the most recently added server
    whose production Python version has been replaced, so every probe touches real, changed data.
    Falls back to the newest server with any production Python version (tiny databases)."""
    row = conn.execute(
        "SELECT e.name, m.valid_from FROM memories m JOIN entities e ON e.id = m.entity_id "
        "WHERE m.attribute = 'python_version' AND m.scope = 'production' AND m.status = 'historical' "
        "AND e.name LIKE 'Server %' ORDER BY m.id DESC LIMIT 1").fetchone()
    if row is None:
        row = conn.execute(
            "SELECT e.name, m.valid_from FROM memories m JOIN entities e ON e.id = m.entity_id "
            "WHERE m.attribute = 'python_version' AND m.scope = 'production' AND e.name LIKE 'Server %' "
            "ORDER BY m.id DESC LIMIT 1").fetchone()
    if row is None:
        raise RuntimeError("The benchmark database has no server with a production Python version.")
    return row[0], (row[1] or "2010-01-01")[:10]


PROBE_AT = "2030-01-01T09:00:00"


def _upgrade_text(conn) -> str:
    return f"{_probe(conn)[0]} was upgraded to Python 3.13 in production."


def _dependency_check(conn):
    server = _probe(conn)[0]
    return dependency_form.check(conn, f"Probe App for {server}", server, "depends_on_python_version",
                                 "production")


def _captured_decide_args(conn):
    """The arguments ingest() really passes to the decision engine for the upgrade probe (on a copy)."""
    captured = []
    real = memory_module.decide

    def recorder(*args):
        captured.append(copy_module.deepcopy(args[0]))
        captured.append(args[1:])
        return real(*args)

    scratch = fresh_copy(conn)
    try:
        memory_module.decide = recorder
        memory_module.ingest(scratch, _upgrade_text(conn), "SRE Lead", "normal", PROBE_AT, mode="rules")
    finally:
        memory_module.decide = real
        scratch.close()
    if len(captured) != 2:
        raise RuntimeError(f"Expected one decision for the probe, captured {len(captured) // 2}.")
    claim, rest = captured
    return (claim, *rest)


def _decide(conn, args):
    claim = copy_module.copy(args[0])            # decide() may annotate the claim; give it its own copy
    return memory_module.decide(claim, *args[1:])


def _questions(conn) -> dict:
    server, earlier = _probe(conn)
    return {
        "current": f"What Python version does {server} use in production?",
        "as_of": f"What Python version did {server} use in production on {earlier}?",
        "history": f"When did {server}'s production Python version change?",
        "known_at": f"What did MemoryMesh know about {server}'s Python version on {earlier}?",
    }


def _active_ids(conn) -> list:
    return [r[0] for r in conn.execute("SELECT id FROM memories WHERE status = 'active' ORDER BY id")]


OPERATIONS = [
    Operation("capture_preview_note", "Memory Impact Preview of a typed note (rules): copy + real ingest",
              lambda conn, text: preview_module.preview(conn, text, "SRE Lead", "normal", PROBE_AT, mode="rules"),
              prepare=_upgrade_text),
    Operation("capture_preview_dependency", "Structured dependency: form check + preview",
              lambda conn, _: (lambda c: preview_module.preview(conn, c.text, "Platform Team", "verified", PROBE_AT,
                                                                claims=[c.claim], signal_text=c.signal_text))(
                  _dependency_check(conn))),
    Operation("ingest_note", "ingest() of a typed note (rules extraction, decision, one transaction)",
              lambda conn, text: memory_module.ingest(conn, text, "SRE Lead", "normal", PROBE_AT, mode="rules"),
              prepare=_upgrade_text, writes=True),
    Operation("ingest_dependency", "ingest() of a structured dependency claim",
              lambda conn, check: memory_module.ingest(conn, check.text, "Platform Team", "verified", PROBE_AT,
                                                       demo_claims=[check.claim], claims_method="structured",
                                                       signal_text=check.signal_text),
              prepare=_dependency_check, writes=True),
    Operation("decision_engine", "engine.decide() alone, with the arguments ingest() really passes it",
              _decide, prepare=_captured_decide_args),
    Operation("retrieval_current", "ask(): current value", lambda conn, q: ask(conn, q["current"]),
              prepare=_questions),
    Operation("retrieval_as_of", "ask(): value on a past date", lambda conn, q: ask(conn, q["as_of"]),
              prepare=_questions),
    Operation("retrieval_history", "ask(): change history", lambda conn, q: ask(conn, q["history"]),
              prepare=_questions),
    Operation("retrieval_known_at", "ask(): what was known on a date", lambda conn, q: ask(conn, q["known_at"]),
              prepare=_questions),
    Operation("dependency_impact", "find_impacts(): every upstream change and every flagged memory",
              lambda conn, _: find_impacts(conn)),
    Operation("confidence_all_active", "Support labels for every active memory (revalidation computed "
              "beforehand, untimed)", lambda conn, ctx: assess_many(conn, ctx[0], ctx[1]),
              prepare=lambda conn: (_active_ids(conn), revalidation_reasons(conn))),
    Operation("confidence_with_impact", "Support labels for every active memory, revalidation included",
              lambda conn, ids: assess_many(conn, ids, revalidation_reasons(conn)), prepare=_active_ids),
    Operation("graph_build", "build_graph(): NetworkX graph of every memory and dependency",
              lambda conn, _: build_graph(conn)),
    Operation("graph_build_and_render", "build_graph() + to_dot() (what the Connections page draws)",
              lambda conn, _: to_dot(build_graph(conn))),
]


def _call(op: Operation, conn, context) -> int:
    """One timed call, in nanoseconds. A writing operation gets a fresh copy, made before the clock starts."""
    target = fresh_copy(conn) if op.writes else conn
    try:
        start = time.perf_counter_ns()
        op.run(target, context)
        return time.perf_counter_ns() - start
    finally:
        if op.writes:
            target.close()


def measure_operation(op: Operation, conn, trials: int, warmup: int) -> dict:
    first_conn = fresh_copy(conn)
    try:
        first_ns = _call(op, first_conn, op.prepare(first_conn))
    finally:
        first_conn.close()
    context = op.prepare(conn)
    for _ in range(warmup):
        _call(op, conn, context)
    samples = [_call(op, conn, context) for _ in range(trials)]

    scratch = fresh_copy(conn)
    try:
        scratch_context = op.prepare(scratch)
        tracemalloc.start()
        tracemalloc.reset_peak()
        op.run(scratch, scratch_context)
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
        scratch.close()
    return {"status": "measured", "description": op.description, "writes": op.writes,
            "first_call_ms": round(first_ns / 1e6, 4), "warm": summarize(samples),
            "peak_python_alloc_bytes": peak}


# ---------------- Isolation: no AI, no network ----------------

class NetworkAttempt(RuntimeError):
    pass


@contextlib.contextmanager
def isolated(counter: dict):
    """AI disabled and every outbound connection blocked (and counted) for the duration of a run."""
    def blocked(*args, **kwargs):
        counter["attempts"] += 1
        raise NetworkAttempt("Outbound network access is blocked during a benchmark.")

    saved = (config.GEMINI_API_KEY, config.EXTRACTION_MODE, requests.Session.request, requests.post,
             socket.socket.connect, socket.create_connection)
    config.GEMINI_API_KEY, config.EXTRACTION_MODE = "", "rules"
    requests.Session.request = requests.post = blocked
    socket.socket.connect = socket.create_connection = blocked
    try:
        if llm.is_configured():
            raise RuntimeError("The AI is still configured; refusing to run.")
        yield
    finally:
        (config.GEMINI_API_KEY, config.EXTRACTION_MODE, requests.Session.request, requests.post,
         socket.socket.connect, socket.create_connection) = saved


# ---------------- Environment and cold start ----------------

def _git(*args) -> Optional[str]:
    try:
        out = subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True, timeout=20)
        return out.stdout.strip() if out.returncode == 0 else None
    except (OSError, subprocess.SubprocessError):
        return None


def _package(name: str) -> Optional[str]:
    try:
        return metadata.version(name)
    except metadata.PackageNotFoundError:
        return None


def environment() -> dict:
    status = _git("status", "--porcelain")
    return {
        "memorymesh_version": __version__,
        "git_commit": _git("rev-parse", "HEAD"),
        "git_uncommitted_changes": None if status is None else len(status.splitlines()),
        "python": platform.python_version(),
        "python_implementation": platform.python_implementation(),
        "sqlite": sqlite3.sqlite_version,
        "os": platform.platform(),
        "machine": platform.machine(),
        "processor": platform.processor() or None,
        "logical_cpus": os.cpu_count(),
        "total_ram_bytes": None,                   # not recorded: psutil is not a dependency
        "packages": {p: _package(p) for p in ("streamlit", "networkx", "pandas", "requests")},
    }


COLD_START_CODE = (
    "import time; t = time.perf_counter_ns(); "
    "import memorymesh.memory, memorymesh.preview, memorymesh.retrieval, memorymesh.confidence, "
    "memorymesh.dependency_impact, memorymesh.graph; "
    "print(time.perf_counter_ns() - t)"
)


def cold_start(runs: int) -> Optional[dict]:
    """Importing MemoryMesh in a brand-new Python process (no AI key, no .pyc writing), `runs` times."""
    if runs <= 0:
        return None
    env = {**os.environ, "GEMINI_API_KEY": "paste-disabled", "EXTRACTION_MODE": "rules",
           "MEMORYMESH_DB": ":memory:", "MEMORYMESH_DEMO_DB": ":memory:", "PYTHONDONTWRITEBYTECODE": "1"}
    samples = []
    for _ in range(runs):
        out = subprocess.run([sys.executable, "-B", "-c", COLD_START_CODE], cwd=ROOT, env=env,
                             capture_output=True, text=True, timeout=120)
        if out.returncode != 0:
            raise RuntimeError(f"Cold-start run failed: {out.stderr.strip()[-500:]}")
        samples.append(int(out.stdout.strip().splitlines()[-1]))
    return {"description": "import of the MemoryMesh core modules in a new Python process "
                           "(interpreter start-up itself not included)", "import": summarize(samples)}


# ---------------- A complete run ----------------

def run(sizes=DEFAULT_SIZES, trials: int = 30, warmup: int = 3, seed: int = DEFAULT_SEED,
        cold_start_runs: int = 5, operations=None, progress=None) -> dict:
    if trials < 1 or warmup < 0:
        raise ValueError("trials must be at least 1 and warmup at least 0.")
    operations = OPERATIONS if operations is None else operations
    say = progress or (lambda message: None)
    counter = {"attempts": 0}
    started = datetime.now(timezone.utc)
    result = {"format": FORMAT, "started_utc": started.isoformat(timespec="seconds"),
              "settings": {"sizes": list(sizes), "trials": trials, "warmup": warmup, "seed": seed,
                           "cold_start_runs": cold_start_runs, "storage": "in-memory SQLite",
                           "extraction": "rules", "percentiles": "nearest-rank; p95 needs >= "
                           f"{P95_MIN_TRIALS} trials, p99 needs >= {P99_MIN_TRIALS}"},
              "environment": environment(), "sizes": []}
    with isolated(counter):
        say("cold start ...")
        result["cold_start"] = cold_start(cold_start_runs)
        for size in sizes:
            notes = generate_notes(size, seed)
            say(f"{size} notes: building ...")
            start = time.perf_counter_ns()
            conn = build_database(notes)
            build_ns = time.perf_counter_ns() - start
            try:
                entry = {"notes": size, "build_seconds": round(build_ns / 1e9, 3),
                         "build_ms_per_note": round(build_ns / 1e6 / size, 4), **describe_database(conn),
                         "operations": {}}
                for op in operations:
                    say(f"{size} notes: {op.name}")
                    entry["operations"][op.name] = measure_operation(op, conn, trials, warmup)
                for name, why in NOT_IMPLEMENTED.items():
                    entry["operations"][name] = {"status": "not_implemented", "note": why}
            finally:
                conn.close()
            result["sizes"].append(entry)
    result["finished_utc"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
    result["token_accounting"] = {
        "provider": "none (rules-only)",
        "provider_calls_attempted": counter["attempts"],
        "provider_tokens_actual": 0 if counter["attempts"] == 0 else None,
        "provider_tokens_estimated": None,
        "basis": "The AI key was disabled and every outbound connection was blocked and counted during "
                 "the run. With no provider call, actual provider token usage is zero. No local token "
                 "estimate is made: there is no offline tokenizer for the Gemini models.",
    }
    result["valid"] = counter["attempts"] == 0
    return result


def table(result: dict) -> str:
    """A plain-text summary: one line per operation and size (median, p95, first call)."""
    lines = []
    for entry in result["sizes"]:
        rows = entry["rows"]
        lines.append(f"\n{entry['notes']} notes -> {rows['memories']} memories, {rows['entities']} subjects, "
                     f"{entry['database_bytes'] / 1024:.0f} KiB; built in {entry['build_seconds']} s "
                     f"({entry['build_ms_per_note']} ms per note)")
        lines.append(f"  {'operation':<28} {'median ms':>10} {'p95 ms':>9} {'p99 ms':>9} {'first ms':>9} "
                     f"{'peak KiB':>9}")
        for name, op in entry["operations"].items():
            if op["status"] != "measured":
                lines.append(f"  {name:<28} {'not implemented':>10}")
                continue
            w = op["warm"]
            fmt = lambda v: "-" if v is None else f"{v:.3f}"  # noqa: E731
            lines.append(f"  {name:<28} {fmt(w['median_ms']):>10} {fmt(w['p95_ms']):>9} {fmt(w['p99_ms']):>9} "
                         f"{op['first_call_ms']:>9.3f} {op['peak_python_alloc_bytes'] / 1024:>9.1f}")
    cold = result.get("cold_start")
    if cold:
        lines.append(f"\nCold start (import in a new process): median {cold['import']['median_ms']:.1f} ms "
                     f"over {cold['import']['n']} runs")
    tokens = result["token_accounting"]
    lines.append(f"Provider calls attempted: {tokens['provider_calls_attempted']}; "
                 f"actual provider tokens: {tokens['provider_tokens_actual']}")
    return "\n".join(lines)
