"""Regression: "upgraded from Python X to Python Y" must store Y, not X.

Bug (found in MemoryMesh Lite testing): the rule-based extractor took the FIRST "python X.Y" in the
sentence, i.e. the old version, so the engine saw a repeat of the current value and only reinforced it.
In-memory databases only; no AI.
"""
import pytest

from memorymesh import db
from memorymesh.extractor import extract_with_rules
from memorymesh.memory import ingest

REPORTED = "Server Z (production) was upgraded from Python 3.12 to Python 3.13 on 2026-12-03."


@pytest.mark.parametrize("text, value", [
    (REPORTED, "3.13"),
    ("Server Z was upgraded from Python 3.12 to 3.13 in production.", "3.13"),
    ("Server Z moved from Python 3.11 to 3.12.", "3.12"),
    ("On 2026-06-01 Server Z migrated from Python 3.11 to Python 3.12 in production.", "3.12"),
    ("Server Z downgraded from Python 3.13 to Python 3.12.", "3.12"),
    ("Server Z's Python was upgraded from 3.12 to 3.13.", "3.13"),                  # previously: no claim
    ("Server Z Python version changed from 3.12 to 3.13 in staging.", "3.13"),     # previously: no claim
    ("Server Z went from Python 3.9 to Python 3.10.", "3.10"),                      # 3.10 is not cut to 3.1
    # unchanged: single-version sentences, and 'to ... from' which already worked
    ("Server Z uses Python 3.12 in production.", "3.12"),
    ("Server Z migrated to Python 3.12 in production.", "3.12"),
    ("Server Z switched to Python 3.13 from Python 3.12.", "3.13"),
])
def test_the_new_version_is_extracted(text, value):
    claims = [c for c in extract_with_rules(text, []) if c["attribute"] == "python_version"]
    assert [c["value"] for c in claims] == [value]


def test_scope_and_date_are_kept():
    (claim,) = extract_with_rules(REPORTED, [])
    assert (claim["entity"], claim["scope"], claim["valid_from"]) == ("Server Z", "production", "2026-12-03")


def test_from_without_a_python_version_is_not_a_change():
    # 'from ... to' about something else must not be read as a version change
    (claim,) = [c for c in extract_with_rules("Server Z moved from staging to production with Python 3.12.", [])
                if c["attribute"] == "python_version"]
    assert claim["value"] == "3.12"


def memory(conn, value, scope="production"):
    return conn.execute(db.MEMORY_SELECT + " WHERE e.name = 'Server Z' AND m.value = ? AND m.scope = ?",
                        (value, scope)).fetchone()


@pytest.fixture
def conn():
    c = db.connect(":memory:")
    ingest(c, "Server Z uses Python 3.12 in production.", "Me", "normal", "2026-11-01", mode="rules")
    ingest(c, "Server Z uses Python 3.11 in staging.", "Me", "normal", "2026-11-01", mode="rules")
    yield c
    c.close()


def test_the_reported_statement_replaces_the_old_version(conn):
    report = ingest(conn, REPORTED, "Me", "normal", "2026-12-03", mode="rules")
    (outcome,) = report.outcomes
    assert (outcome.claim.value, outcome.claim.scope) == ("3.13", "production")
    assert outcome.decision.decision == "REPLACE"                      # was: MODIFY · reinforce

    old, new = memory(conn, "3.12"), memory(conn, "3.13")
    assert old["status"] == "historical" and old["valid_to"] == "2026-12-03"     # kept as history
    assert new["status"] == "active" and new["valid_from"] == "2026-12-03" and not new["valid_from_approx"]
    assert new["observation_text"] == REPORTED                                     # provenance
    staging = memory(conn, "3.11", "staging")
    assert staging["status"] == "active" and staging["valid_to"] is None          # other scope untouched


def test_a_staging_upgrade_leaves_production_alone(conn):
    ingest(conn, "Server Z staging was upgraded from Python 3.11 to Python 3.12 on 2026-12-01.",
           "Me", "normal", "2026-12-02", mode="rules")
    assert memory(conn, "3.12", "staging")["status"] == "active"
    assert memory(conn, "3.11", "staging")["status"] == "historical"
    assert memory(conn, "3.12")["status"] == "active"                              # production unchanged


def test_without_a_date_the_received_date_is_used_as_an_estimate(conn):
    ingest(conn, "Server Z was upgraded from Python 3.12 to 3.13 in production.", "Me", "normal", "2026-12-05",
           mode="rules")
    new = memory(conn, "3.13")
    assert new["status"] == "active" and new["valid_from"] == "2026-12-05" and new["valid_from_approx"]
    assert memory(conn, "3.12")["status"] == "historical"


def test_repeating_the_current_value_still_reinforces(conn):
    report = ingest(conn, "Server Z uses Python 3.12 in production.", "Ops", "normal", "2026-12-03", mode="rules")
    assert (report.outcomes[0].decision.decision, report.outcomes[0].decision.sub_type) == ("MODIFY", "reinforce")
