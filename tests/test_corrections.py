"""Regression tests for corrections and the timeline.

C1: a value correction with a written date must not overlap a past period.
"""
import pytest

from memorymesh import db
from memorymesh.engine import decide
from memorymesh.memory import UnsafeReviewAction, ingest, open_reviews, resolve_review
from memorymesh.models import Claim
from test_dates import assert_timeline_consistent
from test_review_safety import snapshot


@pytest.fixture
def conn():
    c = db.connect(":memory:")
    yield c
    assert_timeline_consistent(c)
    c.close()


def add(conn, text, observed, source="Ops Wiki"):
    report = ingest(conn, text, source, "verified", observed, mode="rules")
    assert not report.error, report.error
    return ", ".join(f"{o.decision.decision}/{o.decision.sub_type}" for o in report.outcomes)


def as_of(conn, day):
    from memorymesh.retrieval import ask
    return [r["value"] for r in ask(conn, f"What Python version did Server C use in production on {day}?").facts]


def statuses(conn):
    return {r["value"]: r["status"] for r in conn.execute("SELECT value, status FROM memories")}


@pytest.fixture
def history(conn):
    """3.10 from 2025-01-10 (estimated) until 2026-06-01, then 3.12 from 2026-06-01."""
    add(conn, "Server C uses Python 3.10 in production.", "2025-01-10")
    add(conn, "On 2026-06-01, Server C migrated to Python 3.12 in production.", "2026-06-03")
    return conn


# ---------------- C1: the reproduced case ----------------

def test_c1_dated_correction_inside_a_past_period_goes_to_review(history):
    got = add(history, "Correction: since 2025-06-01 Server C uses Python 3.11 in production, not 3.12.",
              "2026-06-10", "SRE")
    assert got == "REVIEW/conflict"
    # nothing is rewritten: 3.12 stays current (not marked corrected), 3.10 keeps its period
    assert statuses(history) == {"3.10": "historical", "3.12": "active", "3.11": "pending_review"}
    p310 = history.execute("SELECT * FROM memories WHERE value = '3.10'").fetchone()
    assert (p310["valid_from"], p310["valid_to"]) == ("2025-01-10", "2026-06-01")
    # one value per as-of date
    assert as_of(history, "2025-08-01") == ["3.10"]
    assert as_of(history, "2026-06-05") == ["3.12"]


def test_c1_review_explains_the_clash(history):
    add(history, "Correction: since 2025-06-01 Server C uses Python 3.11 in production, not 3.12.", "2026-06-10")
    d = history.execute("SELECT * FROM decisions ORDER BY id DESC LIMIT 1").fetchone()
    assert "2025-06-01" in d["explanation"] and "M1" in d["explanation"] and "2026-06-01" in d["explanation"]


def test_c1_pending_correction_cannot_be_accepted_unsafely(history):
    """The Conflict Centre refuses Accept new (it would end 3.12 before it started) and keeps memory intact."""
    add(history, "Correction: since 2025-06-01 Server C uses Python 3.11 in production, not 3.12.", "2026-06-10")
    pid = open_reviews(history)[0]["id"]
    before = snapshot(history)
    for choice in ("accept_new", "keep_both"):
        with pytest.raises(UnsafeReviewAction):
            resolve_review(history, pid, choice)
    assert snapshot(history) == before
    assert resolve_review(history, pid, "keep_existing").decision == "REJECT"
    assert statuses(history)["3.12"] == "active"


# ---------------- Corrections that do not clash keep the existing behaviour ----------------

def test_dated_correction_starting_where_the_past_period_ends_still_replaces(history):
    got = add(history, "Correction: since 2026-06-01 Server C uses Python 3.11 in production, not 3.12.",
              "2026-06-10")
    assert got == "REPLACE/correction"
    assert statuses(history) == {"3.10": "historical", "3.12": "corrected", "3.11": "active"}
    assert as_of(history, "2025-08-01") == ["3.10"]
    assert as_of(history, "2026-06-05") == ["3.11"]


def test_undated_correction_still_replaces(history):
    assert add(history, "Correction: Server C uses Python 3.11 in production, not 3.12.", "2026-06-10") \
        == "REPLACE/correction"
    assert statuses(history)["3.11"] == "active"
    assert as_of(history, "2025-08-01") == ["3.10"]


def test_dated_correction_without_any_history_still_replaces(conn):
    add(conn, "Server C uses Python 3.12 in production.", "2026-06-01")
    assert add(conn, "Correction: since 2025-06-01 Server C uses Python 3.11 in production, not 3.12.",
               "2026-06-10") == "REPLACE/correction"


# ---------------- Engine-level: unknown starts and refined rows ----------------

CURRENT = {"id": 3, "value": "3.12", "scope": "production", "valid_from": "2026-06-01", "valid_from_approx": 0,
           "attribute": "python_version", "entity_name": "Server C", "source_name": "Ops", "valid_to": None}


def _correction(day):
    return Claim("Server C", "python_version", "3.11", "production", day, False, "correction")


def test_engine_past_period_with_unknown_start_still_clashes():
    past = {**CURRENT, "id": 1, "value": "3.10", "valid_from": None, "valid_from_approx": 1,
            "valid_to": "2026-06-01"}
    d = decide(_correction("2026-05-01"), "normal", [CURRENT], [], history=[past])
    assert (d.decision, d.sub_type) == ("REVIEW", "conflict")
    assert "an unknown date" in d.explanation


def test_engine_row_without_end_date_is_ignored():
    """A row replaced by a more specific value has no end date and is not a past period."""
    refined = {**CURRENT, "id": 1, "value": "3.12", "valid_to": None}
    d = decide(_correction("2026-05-01"), "normal", [CURRENT], [], history=[refined])
    assert (d.decision, d.sub_type) == ("REPLACE", "correction")
