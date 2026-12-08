"""The benchmark harness: correct statistics, a deterministic dataset, probes that exercise the real code
paths, strict isolation (no AI, no network, no configured database) and output that never overwrites.

Databases are in memory; the only files written are under pytest's tmp_path.
"""
import importlib.util
import json
from collections import Counter
from pathlib import Path

import pytest
import requests

from memorymesh import benchmark as bm
from memorymesh import config, llm
from memorymesh import preview as pv

ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture(scope="module")
def small_db():
    conn = bm.build_database(bm.generate_notes(300))
    yield conn
    conn.close()


# ---------------- Statistics ----------------

def test_nearest_rank_percentiles():
    values = list(range(1, 101))                                   # 1..100
    assert bm.percentile(values, 50) == 50
    assert bm.percentile(values, 95) == 95
    assert bm.percentile(values, 99) == 99
    assert bm.percentile(values, 100) == 100
    assert bm.percentile([7], 99) == 7
    with pytest.raises(ValueError):
        bm.percentile([], 50)


@pytest.mark.parametrize("n, has_p95, has_p99", [(1, False, False), (19, False, False), (20, True, False),
                                                 (99, True, False), (100, True, True)])
def test_tail_percentiles_need_enough_trials(n, has_p95, has_p99):
    summary = bm.summarize([1_000_000] * n)                        # 1 ms each
    assert summary["n"] == n and summary["median_ms"] == 1.0
    assert (summary["p95_ms"] is not None) == has_p95
    assert (summary["p99_ms"] is not None) == has_p99
    assert (summary["stdev_ms"] is None) == (n == 1)


def test_summarize_converts_nanoseconds_to_milliseconds():
    s = bm.summarize([1_000_000, 2_000_000, 3_000_000, 4_000_000])
    assert (s["min_ms"], s["median_ms"], s["mean_ms"], s["max_ms"]) == (1.0, 2.5, 2.5, 4.0)


# ---------------- Deterministic dataset ----------------

def test_the_same_seed_gives_the_same_notes_and_another_seed_does_not():
    assert bm.generate_notes(200, 5) == bm.generate_notes(200, 5)
    assert bm.generate_notes(200, 5) != bm.generate_notes(200, 6)


@pytest.mark.parametrize("n", [1, 7, 250])
def test_exactly_n_notes(n):
    assert len(bm.generate_notes(n)) == n


def test_zero_notes_is_refused():
    with pytest.raises(ValueError):
        bm.generate_notes(0)


def test_notes_are_in_the_past_and_in_order():
    notes = bm.generate_notes(500)
    times = [n.observed_at for n in notes]
    assert times == sorted(times) and times[-1] < "2026-01-01"


def test_the_dataset_produces_all_five_decisions_and_dependency_chains(small_db):
    decisions = Counter(r[0] for r in small_db.execute("SELECT decision FROM decisions"))
    assert set(decisions) == {"REPLACE", "MODIFY", "COEXIST", "REJECT", "REVIEW"}
    report = bm.find_impacts(small_db)
    assert report.impacts, "upgrades flag dependent apps for revalidation"
    assert any(i.hops > 1 for i in report.impacts), "some flags travel through more than one hop"


def test_a_database_is_described_with_row_counts_and_size(small_db):
    described = bm.describe_database(small_db)
    assert described["rows"]["observations"] == 300 and described["database_bytes"] > 0
    assert sum(described["memories_by_status"].values()) == described["rows"]["memories"]


# ---------------- The probes exercise real paths ----------------

def run_op(name, conn):
    op = next(o for o in bm.OPERATIONS if o.name == name)
    target = bm.fresh_copy(conn) if op.writes else conn
    return op.run(target, op.prepare(target))


def test_the_note_probes_replace_a_real_value(small_db):
    assert [(d.decision, d.sub_type) for d in run_op("capture_preview_note", small_db).decisions] == \
        [("REPLACE", "supersede")]
    assert [(o.decision.decision, o.decision.sub_type) for o in run_op("ingest_note", small_db).outcomes] == \
        [("REPLACE", "supersede")]
    decision = run_op("decision_engine", small_db)
    assert (decision.decision, decision.sub_type) == ("REPLACE", "supersede")


def test_the_dependency_probes_save_a_structured_link(small_db):
    assert run_op("capture_preview_dependency", small_db).method == "structured"
    report = run_op("ingest_dependency", small_db)
    assert report.method == "structured" and not report.error


@pytest.mark.parametrize("name", ["retrieval_current", "retrieval_as_of", "retrieval_history",
                                  "retrieval_known_at"])
def test_the_questions_find_real_answers(small_db, name):
    text = run_op(name, small_db).text
    assert "[M" in text and "no memory" not in text.lower()


def test_measuring_never_changes_the_database(small_db):
    before = pv.state_token(small_db)
    ops = [o for o in bm.OPERATIONS if o.name in ("ingest_note", "ingest_dependency", "capture_preview_note")]
    for op in ops:
        result = bm.measure_operation(op, small_db, trials=2, warmup=1)
        assert result["status"] == "measured" and result["warm"]["n"] == 2
    assert pv.state_token(small_db) == before


# ---------------- Isolation ----------------

def test_isolation_blocks_and_counts_network_and_disables_the_ai():
    counter = {"attempts": 0}
    key, mode = config.GEMINI_API_KEY, config.EXTRACTION_MODE
    with bm.isolated(counter):
        assert not llm.is_configured() and config.EXTRACTION_MODE == "rules"
        with pytest.raises(bm.NetworkAttempt):
            requests.post("https://example.invalid")
        with pytest.raises(bm.NetworkAttempt):
            requests.get("https://example.invalid")
    assert counter["attempts"] == 2
    assert (config.GEMINI_API_KEY, config.EXTRACTION_MODE) == (key, mode), "settings are restored"


def test_a_run_reports_zero_provider_tokens_and_marks_missing_capabilities(tmp_path, monkeypatch):
    mine, demo = tmp_path / "mine.db", tmp_path / "demo.db"
    monkeypatch.setattr(config, "DB_PATH", mine)
    monkeypatch.setattr(config, "DEMO_DB_PATH", demo)
    ops = [o for o in bm.OPERATIONS if o.name in ("decision_engine", "retrieval_current")]
    result = bm.run(sizes=[30], trials=3, warmup=0, cold_start_runs=0, operations=ops)
    json.dumps(result)                                             # machine-readable
    assert result["valid"] and result["format"] == bm.FORMAT
    tokens = result["token_accounting"]
    assert tokens["provider_calls_attempted"] == 0 and tokens["provider_tokens_actual"] == 0
    assert tokens["provider_tokens_estimated"] is None
    operations = result["sizes"][0]["operations"]
    assert operations["decision_engine"]["status"] == "measured"
    for name in bm.NOT_IMPLEMENTED:
        assert operations[name]["status"] == "not_implemented" and "median_ms" not in operations[name]
    assert result["environment"]["python"] and result["environment"]["sqlite"]
    assert not mine.exists() and not demo.exists(), "the configured databases were never opened"


def test_a_network_attempt_makes_the_run_invalid(monkeypatch):
    def leaky(conn, _):
        requests.post("https://example.invalid")

    op = bm.Operation("leaky", "tries the network", lambda conn, ctx: _swallow(leaky, conn))
    result = bm.run(sizes=[10], trials=1, warmup=0, cold_start_runs=0, operations=[op])
    assert not result["valid"] and result["token_accounting"]["provider_tokens_actual"] is None


def _swallow(fn, conn):
    try:
        fn(conn, None)
    except bm.NetworkAttempt:
        pass


def test_invalid_settings_are_refused():
    with pytest.raises(ValueError):
        bm.run(sizes=[10], trials=0, cold_start_runs=0)


# ---------------- scripts/benchmark.py ----------------

SCRIPT_ENV = ("GEMINI_API_KEY", "EXTRACTION_MODE", "MEMORYMESH_DB", "MEMORYMESH_DEMO_DB")


def load_script(monkeypatch):
    """The script sets these variables when it is loaded; monkeypatch restores them after the test."""
    for name in SCRIPT_ENV:
        monkeypatch.setenv(name, "placeholder")
    spec = importlib.util.spec_from_file_location("benchmark_script", ROOT / "scripts" / "benchmark.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_the_script_writes_json_and_never_overwrites(tmp_path, monkeypatch, capsys):
    script = load_script(monkeypatch)
    monkeypatch.setattr(bm, "OPERATIONS", [o for o in bm.OPERATIONS if o.name == "decision_engine"])
    out = tmp_path / "result.json"
    assert script.main(["--sizes", "20", "--trials", "2", "--warmup", "0", "--cold-start-runs", "0",
                        "--output", str(out)]) == 0
    data = json.loads(out.read_text(encoding="utf-8"))
    assert data["valid"] and data["sizes"][0]["notes"] == 20
    assert "decision_engine" in capsys.readouterr().out
    before = out.read_bytes()
    assert script.main(["--sizes", "20", "--trials", "2", "--cold-start-runs", "0", "--output", str(out)]) == 1
    assert out.read_bytes() == before


def test_the_default_file_name_records_time_and_commit(monkeypatch):
    script = load_script(monkeypatch)
    name = script.default_output({"started_utc": "2026-12-05T10:11:12+00:00",
                                  "environment": {"git_commit": "abcdef123", "git_uncommitted_changes": 3}}).name
    assert name == "benchmark-20261205T101112Z-abcdef1-dirty.json"
