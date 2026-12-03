"""H3 regression tests: the rule-based extractor must capture the database host itself,
not linking words ('now', 'changed', 'not'). A negated sentence keeps the DENIED host as the
value and is marked negated, so it goes to review and is never stored as true.

Extraction tests need no database; end-to-end tests use in-memory databases only.
"""
import pytest

from memorymesh import db
from memorymesh.extractor import extract, extract_with_rules
from memorymesh.memory import UnsafeReviewAction, ingest, open_reviews, resolve_review


def claim(text):
    result = extract(text, "2026-06-01", ["Server A"], mode="rules")
    assert not result.error, result.error
    hosts = [c for c in result.claims if c.attribute == "database_host"]
    assert len(hosts) == 1, hosts
    return hosts[0]


# ---------------- The three audit examples ----------------

@pytest.mark.parametrize("text, value, claim_type", [
    ("The database host is now db-02.", "db-02", "update"),
    ("The database host was changed to db-03.", "db-03", "update"),
])
def test_audit_examples_capture_the_host(text, value, claim_type):
    c = claim(text)
    assert (c.value, c.claim_type, c.negated) == (value, claim_type, False)


def test_audit_negation_example_keeps_the_denied_host():
    c = claim("The database host is not db-01.")
    assert (c.value, c.negated) == ("db-01", True)


# ---------------- Normal hosts and other phrasings ----------------

@pytest.mark.parametrize("text, value", [
    ("Server A's database host is db-01.", "db-01"),
    ("Server A's database host was db-00.", "db-00"),
    ("Server A's database server is db-04 in staging.", "db-04"),
    ("Server A's database host = 10.0.0.5", "10.0.0.5"),
    ("Server A's database host: db-05.", "db-05"),
    ("Server A's database host has been updated to db01.prod.example.com.", "db01.prod.example.com"),
    ("Server A's database host is set to DB-07!", "db-07"),
    ("Server A's database host changed from db-01 to db-03.", "db-03"),
    ("Server A's database host has changed to db-08.", "db-08"),
    ("Server A's database host was moved to 192.168.1.20.", "192.168.1.20"),
    ("Server A's Database Host Is Now DB-09.", "db-09"),
    ("Server A's database host is db_primary-2, says ops.", "db_primary-2"),
])
def test_host_is_captured(text, value):
    c = claim(text)
    assert (c.value, c.negated) == (value, False)


@pytest.mark.parametrize("text", [
    "Server A's database host is no longer db-01.",
    "Server A's database host is not db-01 anymore, it was removed.",
    "Server A's database host is NOT db-01.",
])
def test_negation_keeps_the_denied_host(text):
    c = claim(text)
    assert (c.value, c.negated) == ("db-01", True)


@pytest.mark.parametrize("text", [
    "Server A's database host is now.",
    "Server A's database host was changed.",
    "The database server crashed.",
])
def test_no_claim_rather_than_a_linking_word(text):
    assert not [c for c in extract_with_rules(text, ["Server A"]) if c["attribute"] == "database_host"]


# ---------------- End to end (in-memory) ----------------

@pytest.fixture
def conn():
    c = db.connect(":memory:")
    ingest(c, "Server A's database host is db-01.", "Ops Wiki", "verified", "2026-01-01", mode="rules")
    yield c
    c.close()


def add(conn, text, observed="2026-02-01"):
    report = ingest(conn, text, "Ops Wiki", "verified", observed, mode="rules")
    assert not report.error, report.error
    return ", ".join(f"{o.decision.decision}/{o.decision.sub_type}" for o in report.outcomes)


def active_hosts(conn):
    return [r["value"] for r in conn.execute("SELECT value FROM memories WHERE status = 'active'")]


@pytest.mark.parametrize("text, host", [("Server A's database host is now db-02.", "db-02"),
                                        ("Server A's database host was changed to db-03.", "db-03")])
def test_updates_replace_with_the_real_host(conn, text, host):
    assert add(conn, text) == "REPLACE/supersede"
    assert active_hosts(conn) == [host]


def test_negated_host_goes_to_review_and_is_never_stored_as_true(conn):
    assert add(conn, "Server A's database host is not db-01.") == "REVIEW/negated"
    pid = open_reviews(conn)[0]["id"]
    assert conn.execute("SELECT value FROM memories WHERE id = ?", (pid,)).fetchone()[0] == "db-01"
    with pytest.raises(UnsafeReviewAction):
        resolve_review(conn, pid, "accept_new")
    assert active_hosts(conn) == ["db-01"]
    assert resolve_review(conn, pid, "end_current").sub_type == "human_end"
    assert active_hosts(conn) == []                       # no replacement value invented


# ---------------- Full pipeline: claim type, decision and resulting state ----------------

@pytest.mark.parametrize("text, value, claim_type, decision, active", [
    # change phrasings replace the current host (db-01)
    ("Server A's database host is now db-02.", "db-02", "update", "REPLACE/supersede", ["db-02"]),
    ("Server A's database host was changed to db-03.", "db-03", "update", "REPLACE/supersede", ["db-03"]),
    ("Server A's database host changed from db-01 to db-03.", "db-03", "update", "REPLACE/supersede", ["db-03"]),
    ("Server A's database host was changed from db-01 to db-03.", "db-03", "update", "REPLACE/supersede", ["db-03"]),
    ("Server A's database host was set to db-07.", "db-07", "update", "REPLACE/supersede", ["db-07"]),
    ("Server A's database host has been set to db-07.", "db-07", "update", "REPLACE/supersede", ["db-07"]),
    ("Server A's database host has been updated to db01.prod.example.com.", "db01.prod.example.com", "update",
     "REPLACE/supersede", ["db01.prod.example.com"]),
    ("Server A's database host has changed to db-08.", "db-08", "update", "REPLACE/supersede", ["db-08"]),
    ("Server A's database host was moved to 192.168.1.20.", "192.168.1.20", "update", "REPLACE/supersede",
     ["192.168.1.20"]),
    # no change word: a different host is a conflict for a human ('is set to' describes a state)
    ("Server A's database host is set to DB-07!", "db-07", "statement", "REVIEW/conflict", ["db-01"]),
    ("Server A's database host: db-05.", "db-05", "statement", "REVIEW/conflict", ["db-01"]),
    ("Server A's database host is db-06.", "db-06", "statement", "REVIEW/conflict", ["db-01"]),
    # negation: review, never stored as true
    ("Server A's database host is no longer db-01.", "db-01", "update", "REVIEW/negated", ["db-01"]),
])
def test_full_pipeline_decision_and_state(conn, text, value, claim_type, decision, active):
    report = ingest(conn, text, "Ops Wiki", "verified", "2026-02-01", mode="rules")
    assert not report.error, report.error
    (outcome,) = report.outcomes
    assert (outcome.claim.value, outcome.claim.claim_type, outcome.claim.scope) == (value, claim_type, "general")
    assert f"{outcome.decision.decision}/{outcome.decision.sub_type}" == decision
    assert active_hosts(conn) == active


@pytest.mark.parametrize("text, scope", [
    ("Server A's database host is db01.prod.example.com.", "general"),     # 'prod' inside a host name
    ("Server A's database host is prod-db-1.", "general"),
    ("Server A's database host is db-prod.", "general"),
    ("Server A's database host is db-09 in production.", "production"),
    ("Server A's database host is db-09 in prod.", "production"),
    ("Server A's database host is db-09 (staging).", "staging"),
    ("Server A's database host is db-09 in QA.", "test"),
])
def test_scope_is_not_read_from_inside_a_host_name(text, scope):
    assert claim(text).scope == scope


# ---------------- "changed from X to Y": X must be the stored value ----------------

def test_previous_value_is_read_from_the_text():
    assert claim("Server A's database host changed from db-01 to db-03.").previous_value == "db-01"
    assert claim("Server A's database host was changed from DB-01 to db-03.").previous_value == "db-01"
    assert claim("Server A's database host is now db-02.").previous_value is None


def test_matching_previous_value_replaces_automatically(conn):
    assert add(conn, "Server A's database host changed from db-01 to db-03.") == "REPLACE/supersede"
    assert active_hosts(conn) == ["db-03"]


@pytest.mark.parametrize("text", ["Server A's database host changed from db-99 to db-03.",
                                  "Server A's database host was changed from db-99 to db-03."])
def test_mismatching_previous_value_goes_to_review(conn, text):
    before = [tuple(r) for r in conn.execute("SELECT * FROM memories")]
    assert add(conn, text) == "REVIEW/conflict"
    explanation = conn.execute("SELECT explanation FROM decisions ORDER BY id DESC LIMIT 1").fetchone()[0]
    assert "changed from 'db-99' to 'db-03'" in explanation and "does not match the stored value" in explanation
    assert [tuple(r) for r in conn.execute("SELECT * FROM memories WHERE id <= ?", (len(before),))] == before
    assert active_hosts(conn) == ["db-01"]                                   # kept until a human decides
    pid = open_reviews(conn)[0]["id"]
    assert conn.execute("SELECT value FROM memories WHERE id = ?", (pid,)).fetchone()[0] == "db-03"


def test_previous_value_without_a_stored_host_invents_no_history():
    c = db.connect(":memory:")
    assert add(c, "Server A's database host changed from db-99 to db-03.") == "COEXIST/new_fact"
    assert [tuple(r) for r in c.execute("SELECT value, status FROM memories")] == [("db-03", "active")]
    assert not c.execute("SELECT 1 FROM memories WHERE value = 'db-99'").fetchone()
    c.close()


def test_is_set_to_still_goes_to_review(conn):
    assert add(conn, "Server A's database host is set to db-07.") == "REVIEW/conflict"
    assert active_hosts(conn) == ["db-01"]


# ---------------- The previous-value check on other attribute types ----------------
# AI-style claims (demo_claims) still go through finalize_claim and the engine, like the AI path.

def _ingest_raw(conn, text, raw, observed):
    report = ingest(conn, text, "Ops", "verified", observed, demo_claims=[raw])
    (outcome,) = report.outcomes
    return outcome


def _py(value, day=None):
    return {"entity": "Server C", "attribute": "python_version", "value": value, "scope": "production",
            "valid_from": day}


@pytest.mark.parametrize("previous, decision, active", [
    ("3.11", "REPLACE/supersede", ["3.12"]),        # matches the stored 3.11
    ("3.10", "REVIEW/conflict", ["3.11"]),          # does not match: 3.11 kept
])
def test_python_version_previous_value(previous, decision, active):
    c = db.connect(":memory:")
    _ingest_raw(c, "Server C uses Python 3.11 in production.", _py("3.11"), "2026-01-01")
    o = _ingest_raw(c, f"Server C's production Python changed from {previous} to 3.12.", _py("3.12"), "2026-06-10")
    assert (o.claim.previous_value, o.claim.claim_type) == (previous, "update")
    assert f"{o.decision.decision}/{o.decision.sub_type}" == decision
    assert active_hosts(c) == active
    c.close()


def test_matching_previous_value_still_refines():
    c = db.connect(":memory:")
    _ingest_raw(c, "Server C uses Python 3.12 in production.", _py("3.12"), "2026-01-01")
    o = _ingest_raw(c, "Server C's production Python changed from 3.12 to 3.12.4.", _py("3.12.4"), "2026-06-10")
    assert f"{o.decision.decision}/{o.decision.sub_type}" == "MODIFY/refine"
    c.close()


def test_deadline_and_diet_previous_value():
    c = db.connect(":memory:")
    _ingest_raw(c, "The deadline for Apollo is 2026-11-01.",
                {"entity": "Apollo", "attribute": "deadline", "value": "2026-11-01"}, "2026-01-01")
    o = _ingest_raw(c, "The deadline for Apollo changed from 2026-11-01 to 2026-12-10.",
                    {"entity": "Apollo", "attribute": "deadline", "value": "2026-12-10"}, "2026-06-10")
    assert f"{o.decision.decision}/{o.decision.sub_type}" == "REPLACE/supersede"
    _ingest_raw(c, "Alice is vegetarian.", {"entity": "Alice", "attribute": "diet", "value": "vegetarian"},
                "2026-01-01")
    o = _ingest_raw(c, "Alice changed from pescatarian to vegan.",
                    {"entity": "Alice", "attribute": "diet", "value": "vegan"}, "2026-06-10")
    assert f"{o.decision.decision}/{o.decision.sub_type}" == "REVIEW/conflict"
    c.close()


def test_multi_valued_attribute_is_not_affected():
    c = db.connect(":memory:")
    _ingest_raw(c, "Apollo uses the library pandas.",
                {"entity": "Apollo", "attribute": "uses_library", "value": "pandas"}, "2026-01-01")
    o = _ingest_raw(c, "Apollo moved from numpy to polars.",
                    {"entity": "Apollo", "attribute": "uses_library", "value": "polars"}, "2026-06-10")
    assert f"{o.decision.decision}/{o.decision.sub_type}" == "COEXIST/multi_value"
    c.close()


def test_unrelated_from_to_phrase_is_not_a_previous_value():
    c = db.connect(":memory:")
    o = _ingest_raw(c, "Server C (moved from rack 4 to rack 7) uses Python 3.12 in production now.",
                    _py("3.12"), "2026-06-10")
    assert o.claim.previous_value is None
    c.close()


def _history_c(c):
    """3.10 from 2025-01-01 to 2026-01-01 (written dates), then 3.12 from 2026-01-01."""
    _ingest_raw(c, "On 2025-01-01 Server C migrated to Python 3.10 in production.", _py("3.10", "2025-01-01"),
                "2025-01-02")
    _ingest_raw(c, "On 2026-01-01 Server C migrated to Python 3.12 in production.", _py("3.12", "2026-01-01"),
                "2026-01-02")


def _periods(c):
    return [(r["value"], r["valid_from"], r["valid_to"], r["status"]) for r in c.execute("SELECT * FROM memories")]


def _as_of(c, day):
    from memorymesh.retrieval import ask
    return [r["value"] for r in ask(c, f"What Python version did Server C use in production on {day}?").facts]


def test_backdated_previous_value_matching_the_history_is_applied():
    """The stated previous value (3.10) is the value on 2025-06-01, so the period is split as usual."""
    c = db.connect(":memory:")
    _history_c(c)
    o = _ingest_raw(c, "On 2025-06-01 Server C's production Python changed from 3.10 to 3.11.",
                    _py("3.11", "2025-06-01"), "2026-06-10")
    assert f"{o.decision.decision}/{o.decision.sub_type}" == "COEXIST/historical_split"
    assert _periods(c) == [("3.10", "2025-01-01", "2025-06-01", "historical"),
                           ("3.12", "2026-01-01", None, "active"),
                           ("3.11", "2025-06-01", "2026-01-01", "historical")]
    assert [_as_of(c, d) for d in ("2025-03-01", "2025-08-01", "2026-03-01")] == [["3.10"], ["3.11"], ["3.12"]]
    c.close()


def test_backdated_previous_value_not_matching_the_history_goes_to_review():
    c = db.connect(":memory:")
    _history_c(c)
    before = _periods(c)
    o = _ingest_raw(c, "On 2025-06-01 Server C's production Python changed from 3.9 to 3.11.",
                    _py("3.11", "2025-06-01"), "2026-06-10")
    assert f"{o.decision.decision}/{o.decision.sub_type}" == "REVIEW/conflict"
    assert "on that date memory holds M1" in o.decision.explanation
    assert "valid 2025-01-01 to 2026-01-01" in o.decision.explanation
    assert "3.12" not in o.decision.explanation.split("Signals")[0]          # not compared with today's value
    assert _periods(c)[:2] == before
    c.close()


@pytest.mark.parametrize("setup, text, day, reason", [
    # a date before any stored period
    ("history", "On 2024-06-01 Server C's production Python changed from 3.8 to 3.9.", "2024-06-01",
     "no single past period with a known start that covers 2024-06-01"),
    # the period before has an unknown start (cleared by an earlier written change date)
    ("unknown_start", "On 2025-03-01 Server C's production Python changed from 3.10 to 3.11.", "2025-03-01",
     "no single past period with a known start that covers 2025-03-01"),
    # only the current value exists, with an estimated start after the date
    ("estimated_current", "On 2025-06-01 Server C's production Python changed from 3.10 to 3.11.", "2025-06-01",
     "no single past period with a known start that covers 2025-06-01"),
])
def test_backdated_previous_value_that_cannot_be_verified_goes_to_review(setup, text, day, reason):
    c = db.connect(":memory:")
    if setup == "history":
        _history_c(c)
    elif setup == "unknown_start":
        _ingest_raw(c, "Server C uses Python 3.10 in production.", _py("3.10"), "2026-01-01")
        _ingest_raw(c, "On 2025-06-01 Server C migrated to Python 3.12 in production.", _py("3.12", "2025-06-01"),
                    "2026-01-02")
        assert _periods(c)[0] == ("3.10", None, "2025-06-01", "historical")
    else:
        _ingest_raw(c, "Server C uses Python 3.10 in production.", _py("3.10"), "2026-01-01")
    before = _periods(c)
    value = text.split(" to ")[-1].rstrip(".")
    o = _ingest_raw(c, text, _py(value, day), "2026-06-10")
    assert f"{o.decision.decision}/{o.decision.sub_type}" == "REVIEW/conflict"
    assert "cannot be safely verified" in o.decision.explanation and reason in o.decision.explanation
    assert _periods(c)[:len(before)] == before                                 # nothing replaced or split
    c.close()


def test_ordinary_update_with_previous_value_is_unchanged():
    """Not backdated: compared with the current value, as before."""
    c = db.connect(":memory:")
    _history_c(c)
    o = _ingest_raw(c, "On 2026-06-01 Server C's production Python changed from 3.12 to 3.13.",
                    _py("3.13", "2026-06-01"), "2026-06-10")
    assert f"{o.decision.decision}/{o.decision.sub_type}" == "REPLACE/supersede"
    c.close()
