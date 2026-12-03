"""Regression tests for C4: 'What did MemoryMesh know on date X' (known_at).

The answer must list only the values MemoryMesh treated as current at the end of that day:
not past periods stored straight away as history, and not claims still waiting for review.
"""
import pytest

from memorymesh import db
from memorymesh.memory import ingest, open_reviews, resolve_review
from memorymesh.retrieval import ask
from test_dates import assert_timeline_consistent
from test_review_safety import snapshot

REVIEWED_AT = "2025-06-15T12:00:00"


@pytest.fixture
def conn():
    c = db.connect(":memory:")
    yield c
    assert_timeline_consistent(c)
    c.close()


def add(conn, text, observed):
    report = ingest(conn, text, "Ops Wiki", "verified", observed, mode="rules")
    assert not report.error, report.error
    return ", ".join(f"{o.decision.decision}/{o.decision.sub_type}" for o in report.outcomes)


def knew(conn, day, what="Server C's production Python version"):
    return [r["value"] for r in ask(conn, f"What did MemoryMesh know about {what} on {day}?").facts]


def knew_host(conn, day):
    return knew(conn, day, "Server A's database host")


def review(conn, choice, monkeypatch):
    """Resolve the one open review at a fixed moment, so acceptance dates are deterministic."""
    with monkeypatch.context() as m:
        m.setattr(db, "now_iso", lambda: REVIEWED_AT)
        return resolve_review(conn, open_reviews(conn)[0]["id"], choice)


@pytest.fixture
def host_conflict(conn):
    """db-01 received 2025-02-01; db-02 received 2025-03-01 conflicts and waits for review."""
    add(conn, "Server A's database host is db-01.", "2025-02-01")
    assert add(conn, "Server A's database host is db-02.", "2025-03-01") == "REVIEW/conflict"
    return conn


# ---------------- Rows stored directly as past periods ----------------

def test_backdated_past_fact_is_not_a_current_belief(conn):
    add(conn, "On 2025-01-01 Server C migrated to Python 3.10 in production.", "2025-01-02")
    assert add(conn, "On 2024-03-01 Server C used Python 3.8 in production.", "2025-03-01") == "COEXIST/historical"
    assert knew(conn, "2025-02-01") == ["3.10"]
    assert knew(conn, "2025-06-01") == ["3.10"]


def test_period_split_is_not_a_current_belief(conn):
    add(conn, "On 2025-01-01 Server C migrated to Python 3.10 in production.", "2025-01-02")
    add(conn, "On 2026-06-01 Server C migrated to Python 3.12 in production.", "2026-06-02")
    assert add(conn, "On 2025-06-01 Server C was downgraded to Python 3.9 in production.",
               "2026-06-04") == "COEXIST/historical_split"
    assert knew(conn, "2026-06-03") == ["3.12"]
    assert knew(conn, "2026-06-10") == ["3.12"]


# ---------------- Claims decided in review ----------------

def test_accepted_claim_is_believed_only_from_its_acceptance(host_conflict, monkeypatch):
    conn = host_conflict
    assert review(conn, "accept_new", monkeypatch).decision == "REPLACE"
    assert knew_host(conn, "2025-02-15") == ["db-01"]
    assert knew_host(conn, "2025-03-01") == ["db-01"]       # received, but only waiting for review
    assert knew_host(conn, "2025-06-14") == ["db-01"]
    assert knew_host(conn, "2025-06-15") == ["db-02"]       # accepted that day
    assert knew_host(conn, "2025-09-01") == ["db-02"]


def test_before_acceptance_only_the_old_value(host_conflict):
    assert knew_host(host_conflict, "2025-03-10") == ["db-01"]


def test_keep_existing_keeps_the_old_value(host_conflict, monkeypatch):
    conn = host_conflict
    assert review(conn, "keep_existing", monkeypatch).decision == "REJECT"
    for day in ("2025-03-10", "2025-06-15", "2025-09-01"):
        assert knew_host(conn, day) == ["db-01"], day


def test_keep_both_shows_both_values_only_after_acceptance(monkeypatch):
    # Own connection: Keep both deliberately leaves two current values (Option 1 design),
    # which the strict timeline teardown would reject.
    conn = db.connect(":memory:")
    add(conn, "Server A's database host is db-01.", "2025-02-01")
    add(conn, "Server A's database host is db-02.", "2025-03-01")
    review(conn, "keep_both", monkeypatch)
    assert knew_host(conn, "2025-03-10") == ["db-01"]
    assert knew_host(conn, "2025-06-14") == ["db-01"]
    assert sorted(knew_host(conn, "2025-06-15")) == ["db-01", "db-02"]
    conn.close()


# ---------------- Behaviour that must not change ----------------

def test_normal_updates_give_one_value(conn):
    add(conn, "On 2025-01-01 Server C migrated to Python 3.10 in production.", "2025-01-02")
    add(conn, "On 2026-06-01 Server C migrated to Python 3.12 in production.", "2026-06-02")
    assert knew(conn, "2025-06-01") == ["3.10"]
    assert knew(conn, "2026-06-02") == ["3.12"]
    assert knew(conn, "2026-09-01") == ["3.12"]


def test_nothing_before_the_first_record(conn):
    add(conn, "On 2025-01-01 Server C migrated to Python 3.10 in production.", "2025-01-02")
    answer = ask(conn, "What did MemoryMesh know about Server C's production Python version on 2025-01-01?")
    assert answer.facts == []
    assert "had not recorded anything" in answer.text


def test_more_specific_value_replaces_the_less_specific_one(conn):
    add(conn, "Server C uses Python 3.12 in production.", "2026-06-01")
    assert add(conn, "Server C uses Python 3.12.4 in production.", "2026-06-05") == "MODIFY/refine"
    assert knew(conn, "2026-06-03") == ["3.12"]
    assert knew(conn, "2026-06-05") == ["3.12.4"]


def test_corrected_value_is_no_longer_believed(conn):
    add(conn, "On 2025-01-01 Server C migrated to Python 3.10 in production.", "2025-01-02")
    assert add(conn, "Correction: since 2025-01-01 Server C uses Python 3.11 in production, not 3.10.",
               "2025-05-01") == "REPLACE/correction"
    assert knew(conn, "2025-04-30") == ["3.10"]
    assert knew(conn, "2025-05-01") == ["3.11"]


def test_one_value_per_scope(conn):
    add(conn, "On 2025-01-01 Server C migrated to Python 3.10 in production.", "2025-01-02")
    add(conn, "On 2025-02-01 Server C migrated to Python 3.11 in staging.", "2025-02-02")
    add(conn, "On 2024-06-01 Server C used Python 3.9 in staging.", "2025-03-01")       # backdated, staging
    add(conn, "On 2025-04-01 Server C migrated to Python 3.12 in production.", "2025-04-02")
    rows = ask(conn, "What did MemoryMesh know about Server C's Python version on 2025-05-01?").facts
    assert sorted((r["scope"], r["value"]) for r in rows) == [("production", "3.12"), ("staging", "3.11")]


def test_known_at_questions_change_nothing(host_conflict, monkeypatch):
    conn = host_conflict
    review(conn, "accept_new", monkeypatch)
    add(conn, "On 2024-01-01 Server A's database host was db-00.", "2025-07-01")
    before = snapshot(conn)
    for day in ("2025-01-01", "2025-03-01", "2025-06-15", "2025-08-01"):
        knew_host(conn, day)
    assert snapshot(conn) == before
