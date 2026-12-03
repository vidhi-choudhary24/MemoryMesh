"""Regression tests for resolving reviews in the Conflict Centre.

H1: Accept new must not end a value that belongs to another scope (REVIEW/scope_unclear).
H2: a negated claim ("is not running 3.12") must never become a true value; the reviewer can
    instead end the current value ('end_current').
Plus resolution tests for entity_unclear and unverified_new reviews.

All tests use in-memory databases. A refused action changes nothing (snapshot of six tables).
"""
import pytest

from memorymesh import db
from memorymesh.graph import build_graph
from memorymesh.memory import UnsafeReviewAction, ingest, open_reviews, resolve_review
from memorymesh.retrieval import ask
from test_dates import assert_timeline_consistent
from test_review_safety import snapshot


@pytest.fixture
def conn():
    c = db.connect(":memory:")
    yield c
    assert_timeline_consistent(c)
    c.close()


def add(conn, text, observed, trust="verified", source="Ops Wiki"):
    report = ingest(conn, text, source, trust, observed, mode="rules")
    assert not report.error, report.error
    return ", ".join(f"{o.decision.decision}/{o.decision.sub_type}" for o in report.outcomes)


def pending_id(conn):
    items = open_reviews(conn)
    assert len(items) == 1
    return items[0]["id"]


def refused(conn, choice, reason):
    """The choice is refused, the item stays pending, and no table changes."""
    before = snapshot(conn)
    pid = pending_id(conn)
    with pytest.raises(UnsafeReviewAction, match=reason) as exc:
        resolve_review(conn, pid, choice, "reviewer note")
    assert "Nothing was changed" in str(exc.value)
    assert snapshot(conn) == before
    assert pending_id(conn) == pid


def rows(conn):
    return {r["id"]: (r["value"], r["scope"], r["valid_from"], r["valid_to"], r["status"])
            for r in conn.execute("SELECT * FROM memories")}


def current(conn, question):
    return [(r["scope"], r["value"]) for r in ask(conn, question).facts if r["status"] == "active"]


# ---------------- H1: scope_unclear ----------------

@pytest.fixture
def h1(conn):
    """Exact reproduction: production is 3.10; a claim with no environment says 3.12."""
    add(conn, "Server C uses Python 3.10 in production.", "2026-01-01")
    assert add(conn, "Server C uses Python 3.12.", "2026-02-01") == "REVIEW/scope_unclear"
    return conn


def test_h1_accept_new_does_not_end_the_production_value(h1):
    refused(h1, "accept_new", "value for 'production', but the claim is for 'general'")
    assert current(h1, "What Python version does Server C use in production?") == [("production", "3.10")]


def test_h1_keep_both_stores_the_claim_without_touching_production(h1):
    before = rows(h1)
    pid = pending_id(h1)
    assert resolve_review(h1, pid, "keep_both").sub_type == "human_keep_both"
    after = rows(h1)
    assert {k: v for k, v in after.items() if k != pid} == {k: v for k, v in before.items() if k != pid}
    assert after[pid][1:] == ("general", "2026-02-01", None, "active")
    assert current(h1, "What Python version does Server C use in production?") == [("production", "3.10")]


def test_h1_keep_existing_rejects_the_claim(h1):
    pid = pending_id(h1)
    assert resolve_review(h1, pid, "keep_existing").decision == "REJECT"
    assert rows(h1)[pid][4] == "rejected"
    assert current(h1, "What Python version does Server C use in production?") == [("production", "3.10")]


def test_h1_specific_claim_does_not_end_the_general_value(conn):
    """The other direction: a general value exists, the claim names production."""
    add(conn, "Server C uses Python 3.10.", "2026-01-01")
    assert add(conn, "Server C uses Python 3.12 in production.", "2026-02-01") == "REVIEW/scope_unclear"
    refused(conn, "accept_new", "value for 'general', but the claim is for 'production'")


def test_accept_new_in_the_same_scope_still_replaces(conn):
    add(conn, "Server C uses Python 3.11 in production.", "2026-01-01")
    assert add(conn, "Server C uses Python 3.12 in production.", "2026-02-01") == "REVIEW/conflict"
    assert resolve_review(conn, pending_id(conn), "accept_new").sub_type == "human_accept"
    assert current(conn, "What Python version does Server C use in production?") == [("production", "3.12")]


# ---------------- H2: negated ----------------

@pytest.fixture
def h2(conn):
    """Exact reproduction: production runs 3.12; the text says it no longer does."""
    add(conn, "Server C uses Python 3.12 in production.", "2026-01-01")
    assert add(conn, "Server C is not running Python 3.12 in production anymore.",
               "2026-02-01") == "REVIEW/negated"
    return conn


@pytest.mark.parametrize("choice", ["accept_new", "keep_both"])
def test_h2_accepting_a_negated_claim_is_refused(h2, choice):
    refused(h2, choice, "is NOT true")
    assert current(h2, "What Python version does Server C use in production?") == [("production", "3.12")]


def test_h2_end_current_ends_the_value_and_stores_nothing_new(h2):
    pid = pending_id(h2)
    old = [k for k, v in rows(h2).items() if v[4] == "active"][0]
    evidence_before = h2.execute("SELECT * FROM evidence WHERE memory_id = ?", (old,)).fetchall()
    d = resolve_review(h2, pid, "end_current", "decommissioned")
    assert (d.decision, d.sub_type, d.target_id) == ("MODIFY", "human_end", old)
    assert "No new value is stored" in d.explanation and "estimate" in d.explanation

    after = rows(h2)
    assert after[old] == ("3.12", "production", "2026-01-01", "2026-02-01", "historical")
    assert after[pid][4] == "rejected"                           # the denied value is never active
    assert not h2.execute("SELECT 1 FROM memories WHERE status = 'active'").fetchone()
    assert h2.execute("SELECT * FROM evidence WHERE memory_id = ?", (old,)).fetchall() == evidence_before
    changes = {(h["memory_id"], h["change"], h["field"]) for h in h2.execute("SELECT * FROM memory_history")}
    assert {(old, "ended", "status"), (old, "ended", "valid_to"), (pid, "review_end_current", "status")} <= changes

    assert current(h2, "What Python version does Server C use in production?") == []
    as_of = "What Python version did Server C use in production on {}?"
    assert [r["value"] for r in ask(h2, as_of.format("2026-01-15")).facts] == ["3.12"]
    assert ask(h2, as_of.format("2026-03-01")).facts == []
    assert ("M%d" % pid, "M%d" % old) in {(a, b) for a, b, data in build_graph(h2).edges(data=True)
                                          if data.get("label") == "ended"}


def test_h2_end_current_uses_a_written_date(conn):
    add(conn, "On 2026-01-01 Server C migrated to Python 3.12 in production.", "2026-01-02")
    assert add(conn, "On 2026-03-01 Server C stopped using Python 3.12 in production.",
               "2026-04-01") == "REVIEW/negated"
    d = resolve_review(conn, pending_id(conn), "end_current")
    assert "estimate" not in d.explanation
    assert rows(conn)[1][3:] == ("2026-03-01", "historical")


def test_h2_keep_existing_rejects_the_claim_and_changes_nothing_else(h2):
    pid = pending_id(h2)
    old = [k for k, v in rows(h2).items() if v[4] == "active"][0]
    before = rows(h2)
    old_history = h2.execute("SELECT * FROM memory_history WHERE memory_id = ?", (old,)).fetchall()
    old_evidence = h2.execute("SELECT * FROM evidence WHERE memory_id = ?", (old,)).fetchall()

    d = resolve_review(h2, pid, "keep_existing", "still on 3.12")
    assert (d.decision, d.sub_type, d.target_id) == ("REJECT", "human_reject", old)

    after = rows(h2)
    assert after[old] == before[old] == ("3.12", "production", "2026-01-01", None, "active")
    assert after[pid][4] == "rejected"
    assert h2.execute("SELECT * FROM memory_history WHERE memory_id = ?", (old,)).fetchall() == old_history
    assert h2.execute("SELECT * FROM evidence WHERE memory_id = ?", (old,)).fetchall() == old_evidence
    last = h2.execute("SELECT change, field, old_value, new_value FROM memory_history "
                      "WHERE memory_id = ? ORDER BY id DESC LIMIT 1", (pid,)).fetchone()
    assert tuple(last) == ("review_keep_existing", "status", "pending_review", "rejected")
    assert not open_reviews(h2)


def test_h2_keep_existing_leaves_the_value(h2):
    assert resolve_review(h2, pending_id(h2), "keep_existing").decision == "REJECT"
    assert current(h2, "What Python version does Server C use in production?") == [("production", "3.12")]


def test_end_current_refused_when_the_denied_value_is_not_current(conn):
    add(conn, "Server C uses Python 3.12 in production.", "2026-01-01")
    assert add(conn, "Server C is not running Python 3.11 in production.", "2026-02-01") == "REVIEW/negated"
    refused(conn, "end_current", "not the current value")
    refused(conn, "accept_new", "is NOT true")


def test_end_current_refused_when_it_would_end_before_the_start(conn):
    add(conn, "On 2026-03-01 Server C migrated to Python 3.12 in production.", "2026-03-02")
    assert add(conn, "On 2026-02-01 Server C stopped using Python 3.12 in production.",
               "2026-04-01") == "REVIEW/negated"
    refused(conn, "end_current", "cannot end on 2026-02-01")


def test_end_current_refused_when_nothing_is_stored(conn):
    assert add(conn, "Server C is not running Python 3.12 in production.", "2026-02-01") == "REVIEW/negated"
    refused(conn, "end_current", "nothing matching to end")
    refused(conn, "accept_new", "is NOT true")
    assert resolve_review(conn, pending_id(conn), "keep_existing").decision == "REJECT"


def test_end_current_refused_for_other_review_types(h1):
    refused(h1, "end_current", "only for claims that say a value is no longer true")


# ---------------- entity_unclear and unverified_new ----------------

@pytest.fixture
def unclear(conn):
    assert add(conn, "It uses Python 3.12 in production.", "2026-02-01") == "REVIEW/entity_unclear"
    return conn


def test_entity_unclear_choices(unclear):
    refused(unclear, "end_current", "only for claims")
    pid = pending_id(unclear)
    assert resolve_review(unclear, pid, "keep_existing").decision == "REJECT"
    assert rows(unclear)[pid][4] == "rejected"


def test_entity_unclear_accept_keeps_existing_behaviour(unclear):
    pid = pending_id(unclear)
    assert resolve_review(unclear, pid, "accept_new").sub_type == "human_accept"
    assert rows(unclear)[pid][4] == "active"


@pytest.fixture
def unverified(conn):
    assert add(conn, "Server D uses Python 3.12 in production.", "2026-02-01",
               trust="unverified", source="Forum") == "REVIEW/unverified_new"
    return conn


@pytest.mark.parametrize("choice, status", [("accept_new", "active"), ("keep_both", "active"),
                                            ("keep_existing", "rejected")])
def test_unverified_new_choices(unverified, choice, status):
    pid = pending_id(unverified)
    resolve_review(unverified, pid, choice)
    assert rows(unverified)[pid][4] == status


def test_unverified_new_end_current_refused(unverified):
    refused(unverified, "end_current", "only for claims")


# ---------------- Conflict Centre shows 'End the current value' only for negated claims ----------------

def test_conflict_centre_offers_end_current_only_for_negated_claims(monkeypatch):
    from streamlit.testing.v1 import AppTest
    import datetime
    import streamlit as st
    from memorymesh import config

    monkeypatch.setattr(config, "DB_PATH", config.resolve_db_path(":memory:"))          # in-memory only: no file is opened
    monkeypatch.setattr(config, "DEMO_DB_PATH", config.resolve_db_path(":memory:"))
    monkeypatch.setattr(config, "EXTRACTION_MODE", "rules")
    st.cache_resource.clear()
    try:
        at = AppTest.from_file(str(config.ROOT / "app.py"), default_timeout=60).run()
        at.switch_page("app_pages/capture.py").run()
        for text, day in [("Server C uses Python 3.12 in production.", "2026-01-01"),
                          ("Server C is not running Python 3.12 in production anymore.", "2026-02-01"),
                          ("Server D uses Python 3.10 in production.", "2026-01-01"),
                          ("Server D uses Python 3.11 in production.", "2026-02-01")]:
            at.text_area[0].set_value(text)
            at.date_input[0].set_value(datetime.date.fromisoformat(day))
            at.get("form_submit_button")[0].click().run()               # preview
            at.button(key="capture_confirm").click().run()                # confirm and save
        at.switch_page("app_pages/intelligence.py").run()
        assert not at.exception
        options = sorted(tuple(r.options) for r in at.main.radio)
        assert options == sorted([
            ("Accept the new claim (it replaces the current value)", "Keep the current value (reject the new claim)",
             "Keep both (they are both true)", "End the current value (the text says it is no longer true)"),
            ("Accept the new claim (it replaces the current value)", "Keep the current value (reject the new claim)",
             "Keep both (they are both true)")])
    finally:
        st.cache_resource.clear()
