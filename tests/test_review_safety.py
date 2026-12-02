"""Regression tests: Conflict Centre actions must not break the timeline, and decide()
must not crash on a claim without a date.

A refused action raises UnsafeReviewAction and leaves every table exactly as it was.
"""
import pytest

from memorymesh import db
from memorymesh.engine import decide
from memorymesh.memory import UnsafeReviewAction, ingest, open_reviews, resolve_review
from memorymesh.models import Claim
from test_dates import assert_timeline_consistent

TABLES = ("memories", "memory_history", "evidence", "decisions", "sources", "observations")


@pytest.fixture
def conn():
    c = db.connect(":memory:")
    yield c
    assert_timeline_consistent(c)
    c.close()


def add(conn, text, observed, source="Ops Wiki"):
    report = ingest(conn, text, source, "verified", observed, mode="rules")
    return ", ".join(f"{o.decision.decision}/{o.decision.sub_type}" for o in report.outcomes)


def snapshot(conn):
    return {t: [tuple(r) for r in conn.execute(f"SELECT * FROM {t} ORDER BY rowid")] for t in TABLES}


def pending_id(conn):
    items = open_reviews(conn)
    assert len(items) == 1
    return items[0]["id"]


def assert_refused(conn, choice, reason):
    before = snapshot(conn)
    pid = pending_id(conn)
    with pytest.raises(UnsafeReviewAction, match=reason) as exc:
        resolve_review(conn, pid, choice, "reviewer note")
    assert "Nothing was changed" in str(exc.value)
    assert snapshot(conn) == before                      # facts, history, evidence, decisions untouched
    assert pending_id(conn) == pid                       # still waiting; the choice was not swapped
    return pid


def active_values(conn):
    return sorted(r["value"] for r in conn.execute("SELECT value FROM memories WHERE status = 'active'"))


# ---------------- P2: claim dated inside a past period ----------------

@pytest.fixture
def p2(conn):
    add(conn, "On 2025-01-01 Server C migrated to Python 3.10 in production.", "2025-01-02")
    add(conn, "On 2026-06-01 Server C migrated to Python 3.12 in production.", "2026-06-02")
    assert add(conn, "On 2025-06-01 Server C used Python 3.9 in production.", "2026-06-04") == "REVIEW/conflict"
    return conn


def test_p2_accept_new_is_refused(p2):
    assert_refused(p2, "accept_new", "overlap the past period of M1")
    assert active_values(p2) == ["3.12"]


def test_p2_keep_both_is_refused(p2):
    assert_refused(p2, "keep_both", "overlap the past period of M1")


def test_p2_keep_existing_still_works(p2):
    pid = pending_id(p2)
    assert resolve_review(p2, pid, "keep_existing").decision == "REJECT"
    assert db.get_memory(p2, pid)["status"] == "rejected"
    assert active_values(p2) == ["3.12"]


def test_accept_new_refused_when_another_current_value_would_remain(conn):
    """The compared memory is no longer current, but another value is: accepting would leave two."""
    add(conn, "Server C uses Python 3.10 in production.", "2025-01-10")
    assert add(conn, "Maybe Server C uses Python 3.11 in production.", "2026-03-01") == "REVIEW/uncertain"
    # M1 is replaced from 2026-02-01, so the pending 3.11 (from 2026-03-01) overlaps no past period
    add(conn, "On 2026-02-01 Server C migrated to Python 3.12 in production.", "2026-02-02")
    assert_refused(conn, "accept_new", "M3 \\(3.12\\) is the current value .* two current values")
    assert active_values(conn) == ["3.12"]


# ---------------- P3: undated update received before the current start ----------------

def test_p3_accept_new_is_refused(conn):
    add(conn, "On 2026-06-01 Server C migrated to Python 3.12 in production.", "2026-06-02")
    assert add(conn, "Server C was upgraded to Python 3.13 in production.", "2026-05-01") == "REVIEW/conflict"
    assert_refused(conn, "accept_new", "cannot end on 2026-05-01")
    assert active_values(conn) == ["3.12"]


# ---------------- P4: earlier-dated update blocked by history ----------------

@pytest.fixture
def p4(conn):
    add(conn, "Server C uses Python 3.10 in production.", "2025-01-10")
    add(conn, "Server C was upgraded to Python 3.11 in production.", "2026-03-02")
    assert add(conn, "On 2026-02-01 Server C migrated to Python 3.12 in production.", "2026-03-05") \
        == "REVIEW/conflict"
    return conn


def test_p4_accept_new_is_refused(p4):
    assert_refused(p4, "accept_new", "cannot end on 2026-02-01")
    assert active_values(p4) == ["3.11"]


def test_p4_keep_both_is_refused(p4):
    assert_refused(p4, "keep_both", "overlap the past period")


# ---------------- Safe actions keep working exactly as before ----------------

def test_safe_accept_new_still_replaces(conn):
    add(conn, "Server C uses Python 3.11 in production.", "2026-06-01")
    add(conn, "Server C uses Python 3.12 in production.", "2026-06-10")
    d = resolve_review(conn, pending_id(conn), "accept_new")
    assert (d.decision, d.sub_type) == ("REPLACE", "human_accept")
    assert active_values(conn) == ["3.12"]


def test_keep_both_on_a_plain_conflict_still_allowed():
    """Existing design: 'Keep both' deliberately leaves two current values (not a date problem).
    Uses its own connection because the strict no-overlap check would flag that by design."""
    conn = db.connect(":memory:")
    add(conn, "Server A's database host is db-01.", "2026-06-12")
    add(conn, "Server A's database host is db-02.", "2026-06-13", "Net Wiki")
    assert resolve_review(conn, pending_id(conn), "keep_both").sub_type == "human_keep_both"
    assert active_values(conn) == ["db-01", "db-02"]
    conn.close()


# ---------------- Conflict Centre UI ----------------

def test_conflict_centre_shows_a_warning_and_changes_nothing(tmp_path, monkeypatch):
    from streamlit.testing.v1 import AppTest
    import streamlit as st
    from memorymesh import config

    real = tmp_path / "real.db"
    monkeypatch.setattr(config, "DB_PATH", real)
    monkeypatch.setattr(config, "DEMO_DB_PATH", tmp_path / "demo.db")
    c = db.connect(real)
    add(c, "On 2025-01-01 Server C migrated to Python 3.10 in production.", "2025-01-02")
    add(c, "On 2026-06-01 Server C migrated to Python 3.12 in production.", "2026-06-02")
    add(c, "On 2025-06-01 Server C used Python 3.9 in production.", "2026-06-04")
    pid = pending_id(c)
    before = snapshot(c)
    c.close()

    at = AppTest.from_file(str(config.ROOT / "app.py"), default_timeout=60).run()
    at.sidebar.radio[1].set_value("Conflict Centre").run()
    assert at.radio(key=f"choice_{pid}").value == "accept_new"        # the default choice
    at.button(key=f"save_{pid}").click().run()
    assert not at.exception
    assert any("not safe" in w.value and "Nothing was changed" in w.value for w in at.warning)
    assert not at.success
    st.cache_resource.clear()

    c = db.connect(real)
    assert snapshot(c) == before
    c.close()


# ---------------- Finding 3: a claim with no date ----------------

ROW = {"id": 1, "value": "3.11", "scope": "production", "valid_from": "2026-06-10", "valid_from_approx": 1,
       "attribute": "python_version", "entity_name": "Server C", "source_name": "Ops", "valid_to": None}


@pytest.mark.parametrize("claim_type, approx, expected", [
    ("statement", True, "REVIEW/conflict"),
    ("update", True, "REPLACE/supersede"),
    ("statement", False, "REVIEW/conflict"),     # flagged exact but no date: still no crash
])
def test_decide_does_not_crash_without_a_claim_date(claim_type, approx, expected):
    claim = Claim("Server C", "python_version", "3.12", "production", None, approx, claim_type)
    d = decide(claim, "normal", [ROW], [], history=[{**ROW, "id": 2, "valid_to": "2026-06-10"}])
    assert f"{d.decision}/{d.sub_type}" == expected
