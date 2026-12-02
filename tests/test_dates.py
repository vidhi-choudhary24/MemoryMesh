"""Regression tests for date handling and backdated memories.

Rules being protected:
  * a date that was not written in the text is only an estimate and never decides which came first
  * no date is ever invented
  * periods for the same entity, attribute and scope never overlap or run backwards
  * an as-of question returns at most one value per entity and scope
  * nothing is deleted: memories, sources and evidence are all kept
"""
from collections import Counter

import pytest

from memorymesh import db
from memorymesh.engine import decide
from memorymesh.extractor import finalize_claim
from memorymesh.memory import ingest
from memorymesh.models import Claim
from memorymesh.retrieval import ask


@pytest.fixture
def conn():
    c = db.connect(":memory:")
    yield c
    assert_timeline_consistent(c)
    c.close()


def add(conn, text, observed, source="Ops Wiki", trust="verified"):
    report = ingest(conn, text, source, trust, observed, mode="rules")
    assert not report.error, report.error
    return ", ".join(f"{o.decision.decision}/{o.decision.sub_type}" for o in report.outcomes)


def mem(conn, value):
    return conn.execute("SELECT * FROM memories WHERE value = ? ORDER BY id DESC", (value,)).fetchone()


def as_of(conn, day, scope="production"):
    answer = ask(conn, f"What Python version did Server C use in {scope} on {day}?")
    return [r["value"] for r in answer.facts]


def assert_timeline_consistent(conn):
    """No period ends before it starts, and no two periods overlap (per entity, attribute, scope)."""
    rows = conn.execute(
        "SELECT * FROM memories WHERE status = 'active' "
        "OR (status = 'historical' AND valid_to IS NOT NULL)").fetchall()
    groups = {}
    for r in rows:
        if r["valid_from"] and r["valid_to"]:
            assert r["valid_from"] <= r["valid_to"], f"M{r['id']} ends before it starts"
        if r["valid_from"]:
            groups.setdefault((r["entity_id"], r["attribute"], r["scope"]), []).append(r)
    for key, items in groups.items():
        items.sort(key=lambda r: r["valid_from"])
        for a, b in zip(items, items[1:]):
            assert a["valid_to"] is not None and a["valid_to"] <= b["valid_from"], \
                f"{key}: M{a['id']} ({a['valid_from']}->{a['valid_to']}) overlaps M{b['id']} ({b['valid_from']})"


def counts(conn):
    return {t: conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
            for t in ("memories", "sources", "evidence", "observations")}


# ---------------- Issue 1/2: an estimated start never decides the order ----------------

def test_undated_fact_keeps_an_estimated_start_and_no_invented_date(conn):
    add(conn, "Server C uses Python 3.11 in production.", "2026-06-10")
    m = mem(conn, "3.11")
    assert (m["valid_from"], m["valid_from_approx"]) == ("2026-06-10", 1)


def test_earlier_dated_change_replaces_a_fact_with_an_estimated_start(conn):
    add(conn, "Server C uses Python 3.11 in production.", "2026-06-10")
    before = counts(conn)
    got = add(conn, "On 2026-06-01, Server C migrated to Python 3.12 in production.", "2026-06-12", "SRE")
    assert got == "REPLACE/supersede"

    old, new = mem(conn, "3.11"), mem(conn, "3.12")
    assert new["status"] == "active" and (new["valid_from"], new["valid_from_approx"]) == ("2026-06-01", 0)
    # the old estimate was proven wrong: its start becomes unknown, no date is invented
    assert old["status"] == "historical" and old["valid_from"] is None and old["valid_to"] == "2026-06-01"
    change = conn.execute("SELECT * FROM memory_history WHERE memory_id = ? AND change = 'start_unknown'",
                          (old["id"],)).fetchone()
    assert (change["old_value"], change["new_value"]) == ("2026-06-10", None)
    # nothing was lost: old memory, its source and evidence are still there
    after = counts(conn)
    assert after["memories"] == before["memories"] + 1 and after["evidence"] == before["evidence"] + 1
    assert db.memory_sources(conn, old["id"]) == ["Ops Wiki"]

    assert "3.12" in ask(conn, "What Python version does Server C use in production?").text
    assert as_of(conn, "2026-06-05") == ["3.12"]
    assert as_of(conn, "2026-05-01") == []      # unknown start: MemoryMesh does not guess


def test_earlier_dated_change_blocked_by_history_goes_to_review(conn):
    add(conn, "Server C uses Python 3.10 in production.", "2025-01-10")
    add(conn, "Server C was upgraded to Python 3.11 in production.", "2026-03-02")   # 3.10 ends 03-02
    got = add(conn, "On 2026-02-01 Server C migrated to Python 3.12 in production.", "2026-03-05", "SRE")
    assert got == "REVIEW/conflict"
    assert mem(conn, "3.11")["status"] == "active"


def test_engine_estimated_start_does_not_order_a_dated_update():
    current = {"id": 1, "value": "3.11", "scope": "production", "valid_from": "2026-06-10",
               "valid_from_approx": 1, "attribute": "python_version", "entity_name": "Server C",
               "source_name": "Ops", "valid_to": None}
    claim = Claim("Server C", "python_version", "3.12", "production", "2026-06-01", False, "update")
    assert decide(claim, "normal", [current], []).decision == "REPLACE"


def test_undated_update_received_before_the_current_start_goes_to_review(conn):
    add(conn, "On 2026-06-01 Server C migrated to Python 3.12 in production.", "2026-06-02")
    got = add(conn, "Server C was upgraded to Python 3.13 in production.", "2026-05-01", "SRE")
    assert got == "REVIEW/conflict"
    m = mem(conn, "3.12")
    assert (m["status"], m["valid_from"], m["valid_to"]) == ("active", "2026-06-01", None)
    assert as_of(conn, "2026-06-10") == ["3.12"]


def test_later_written_date_still_replaces_an_estimated_start(conn):
    """Existing correct behaviour: an estimate is the day the value was known, so a later date is later."""
    add(conn, "Server C uses Python 3.10 in production.", "2025-01-10")
    assert add(conn, "On 2026-06-01, Server C migrated to Python 3.12 in production.", "2026-06-03") \
        == "REPLACE/supersede"
    assert mem(conn, "3.10")["valid_from"] == "2025-01-10"     # nothing to clear: no contradiction


# ---------------- Issue 3: backdated history never overlaps ----------------

def test_backdated_fact_ends_where_the_next_period_starts(conn):
    add(conn, "Server C uses Python 3.10 in production.", "2025-01-10")
    add(conn, "On 2026-06-01, Server C migrated to Python 3.12 in production.", "2026-06-03")
    got = add(conn, "On 2024-03-01 Server C used Python 3.8 in production.", "2026-06-04")
    assert got == "COEXIST/historical"
    old = mem(conn, "3.8")
    assert (old["status"], old["valid_from"], old["valid_to"]) == ("historical", "2024-03-01", "2025-01-10")
    assert as_of(conn, "2024-06-01") == ["3.8"]
    assert as_of(conn, "2025-06-01") == ["3.10"]
    assert as_of(conn, "2026-06-05") == ["3.12"]


def test_backdated_statement_inside_a_past_period_goes_to_review(conn):
    add(conn, "On 2025-01-01 Server C migrated to Python 3.10 in production.", "2025-01-02")
    add(conn, "On 2026-06-01 Server C migrated to Python 3.12 in production.", "2026-06-02")
    got = add(conn, "On 2025-06-01 Server C used Python 3.9 in production.", "2026-06-04")
    assert got == "REVIEW/conflict"
    assert mem(conn, "3.9")["status"] == "pending_review"
    assert as_of(conn, "2025-08-01") == ["3.10"]


def test_backdated_change_inside_a_past_period_splits_it(conn):
    add(conn, "On 2025-01-01 Server C migrated to Python 3.10 in production.", "2025-01-02")
    add(conn, "On 2026-06-01 Server C migrated to Python 3.12 in production.", "2026-06-02")
    got = add(conn, "On 2025-06-01 Server C was downgraded to Python 3.9 in production.", "2026-06-04")
    assert got == "COEXIST/historical_split"
    p310, p39 = mem(conn, "3.10"), mem(conn, "3.9")
    assert (p310["valid_from"], p310["valid_to"]) == ("2025-01-01", "2025-06-01")
    assert (p39["status"], p39["valid_from"], p39["valid_to"]) == ("historical", "2025-06-01", "2026-06-01")
    split = conn.execute("SELECT * FROM memory_history WHERE memory_id = ? AND change = 'split'",
                         (p310["id"],)).fetchone()
    assert (split["old_value"], split["new_value"]) == ("2026-06-01", "2025-06-01")
    assert as_of(conn, "2025-03-01") == ["3.10"]
    assert as_of(conn, "2025-08-01") == ["3.9"]
    assert mem(conn, "3.12")["status"] == "active"


def test_backdated_same_value_reinforces_the_past_period(conn):
    add(conn, "On 2025-01-01 Server C migrated to Python 3.10 in production.", "2025-01-02")
    add(conn, "On 2026-06-01 Server C migrated to Python 3.12 in production.", "2026-06-02")
    before = counts(conn)["memories"]
    got = add(conn, "On 2025-06-01 Server C used Python 3.10 in production.", "2026-06-04", "Audit Log")
    assert got == "MODIFY/reinforce"
    assert counts(conn)["memories"] == before
    assert db.memory_sources(conn, mem(conn, "3.10")["id"]) == ["Ops Wiki", "Audit Log"]


# ---------------- As-of answers: at most one value per scope ----------------

def test_more_specific_value_is_the_only_as_of_answer(conn):
    add(conn, "Server C uses Python 3.12 in production.", "2026-06-01")
    assert add(conn, "Server C uses Python 3.12.4 in production.", "2026-06-05") == "MODIFY/refine"
    assert mem(conn, "3.12")["status"] == "historical"           # kept, not deleted
    assert as_of(conn, "2026-06-10") == ["3.12.4"]


def test_as_of_returns_one_value_per_scope_across_a_mixed_history(conn):
    add(conn, "Server C uses Python 3.10 in production.", "2025-01-10")
    add(conn, "Server C uses Python 3.9 in staging.", "2025-01-11")
    add(conn, "On 2026-06-01, Server C migrated to Python 3.12 in production.", "2026-06-03")
    add(conn, "On 2024-03-01 Server C used Python 3.8 in production.", "2026-06-04")
    add(conn, "Server C uses Python 3.12.4 in production.", "2026-06-05")
    for day in ("2024-06-01", "2025-06-01", "2026-06-02", "2026-06-10"):
        rows = ask(conn, f"What Python version did Server C use on {day}?").facts
        per_scope = Counter(r["scope"] for r in rows)
        assert all(n == 1 for n in per_scope.values()), (day, [(r["scope"], r["value"]) for r in rows])


# ---------------- Deadlines: the value date is not a start date ----------------

def test_deadline_date_is_a_value_not_a_start_date():
    c = finalize_claim({"entity": "Project Apollo", "attribute": "deadline", "value": "2026-12-10",
                        "valid_from": "2026-12-10"}, "The deadline for Project Apollo is 2026-12-10.",
                       "2026-06-01")
    assert (c.valid_from, c.valid_from_approx) == ("2026-06-01", True)


def test_moved_deadline_still_replaces(conn):
    add(conn, "The deadline for Project Apollo is 2026-12-10.", "2026-06-01")
    assert add(conn, "The deadline for Project Apollo moved to 15 Dec 2026.", "2026-06-10") == "REPLACE/supersede"


# ---------------- App display ----------------

def test_app_shows_unknown_for_a_cleared_start(tmp_path, monkeypatch):
    from streamlit.testing.v1 import AppTest
    import streamlit as st
    from memorymesh import config

    real = tmp_path / "real.db"
    monkeypatch.setattr(config, "DB_PATH", real)
    monkeypatch.setattr(config, "DEMO_DB_PATH", tmp_path / "demo.db")
    c = db.connect(real)
    add(c, "Server C uses Python 3.11 in production.", "2026-06-10")
    add(c, "On 2026-06-01, Server C migrated to Python 3.12 in production.", "2026-06-12")
    c.close()

    at = AppTest.from_file(str(config.ROOT / "app.py"), default_timeout=60).run()
    at.sidebar.radio[1].set_value("Memory Timeline").run()
    assert not at.exception
    text = " ".join(m.value for m in at.markdown)
    assert "valid **unknown → 2026-06-01**" in text and "None" not in text
    st.cache_resource.clear()
