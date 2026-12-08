"""Dependency impact detection (Phase 3, step B): read-only, attribute-specific, multi-hop, cycle-safe.

In-memory databases only. Upstream facts go through the rule-based extractor; dependency records are
saved claims (dependencies are never read from free text). No AI.
"""
import threading

import pytest

from memorymesh import db
from memorymesh.confidence import NEEDS_ATTENTION, SUPPORTED, assess, assess_many
from memorymesh.dependency_impact import dependency_edges, find_impacts, revalidation_reasons, upstream_changes
from memorymesh.memory import ingest, resolve_review
from memorymesh.preview import state_token

from dependency_reference import assert_equivalent

ATTR = {"python": "depends_on_python_version", "node": "depends_on_nodejs_version",
        "db": "depends_on_database_host", "os": "depends_on_os_version"}


@pytest.fixture
def conn():
    c = db.connect(":memory:")
    yield c
    # Stage 4C: in the final state of every test here, the frozen pre-4C detection, the new find_impacts()
    # (one shared traversal) and trace() agree exactly: ids, paths, hops, reasons, dependency ids, order.
    assert_equivalent(c)
    c.close()


def note(conn, text, date, source="Ops Wiki", trust="verified"):
    report = ingest(conn, text, source, trust, date, mode="rules")
    assert report.error is None and report.outcomes, (text, report.error)
    return report.outcomes[0]


def depend(conn, entity, kind, upstream, date, scope=None, source="Ops Wiki", trust="verified", text=None):
    attribute = ATTR[kind]
    report = ingest(conn, text or f"{entity} depends on {upstream} ({attribute}).", source, trust, date, mode="demo",
                    demo_claims=[{"entity": entity, "attribute": attribute, "value": upstream, "scope": scope}])
    assert report.error is None, report.error
    return report.outcomes[0]


def kind(o):
    return o.decision.decision, o.decision.sub_type


def flagged(report):
    return sorted({i.memory_id for i in report.impacts})


def find_impacts_within(conn, seconds=10):
    """find_impacts(), failing instead of hanging if a cycle is not stopped."""
    result = {}
    worker = threading.Thread(target=lambda: result.setdefault("report", find_impacts(conn)), daemon=True)
    worker.start()
    worker.join(seconds)
    assert "report" in result, "impact detection did not finish: a dependency cycle is not being stopped"
    return result["report"]


def orion_migrates(conn, date="2026-03-02"):
    o = note(conn, "On 2026-03-01, Server Orion migrated to Python 3.12 in production.", date, "SRE Lead", "normal")
    assert kind(o) == ("REPLACE", "supersede")
    return o


@pytest.fixture
def direct(conn):
    """Server Orion runs Python; App Nimbus depends on it for Python and has its own Node.js fact."""
    ids = {"orion_py": note(conn, "Server Orion uses Python 3.11 in production.", "2026-01-01").memory_id,
           "nimbus_node": note(conn, "App Nimbus uses Node.js 22 in production.", "2026-01-02").memory_id,
           "dep": depend(conn, "App Nimbus", "python", "Server Orion", "2026-01-03").memory_id}
    return conn, ids


# ---------------- direct impact ----------------

def test_nothing_is_flagged_before_anything_changes(direct):
    conn, _ = direct
    report = find_impacts(conn)
    assert report.impacts == [] and report.changes == [] and len(report.edges) == 1


def test_a_direct_dependency_is_flagged_with_a_full_explanation(direct):
    conn, ids = direct
    new = orion_migrates(conn).memory_id
    report = find_impacts(conn)
    assert flagged(report) == [ids["nimbus_node"]]
    impact = report.impacts[0]
    assert impact.path == ["Server Orion", "App Nimbus"] and impact.dependency_ids == [ids["dep"]]
    assert impact.hops == 1 and impact.change.change == "superseded"
    assert (impact.change.old_value, impact.change.new_value, impact.change.new_memory_id) == ("3.11", "3.12", new)
    assert impact.reason == (
        f"Revalidation: Server Orion's Python version (production) changed from 3.11 [M{ids['orion_py']}] to "
        f"3.12 [M{new}] (recorded on 2026-03-02). App Nimbus depends on Server Orion for its Python version "
        f"[M{ids['dep']}]. This Node.js version memory was last confirmed on 2026-01-02, before that change.")


def test_the_dependency_record_and_the_changed_entity_are_not_flagged(direct):
    conn, ids = direct
    new = orion_migrates(conn).memory_id
    assert ids["dep"] not in flagged(find_impacts(conn)) and new not in flagged(find_impacts(conn))


def test_events_are_not_flagged(direct):
    conn, ids = direct
    note(conn, "App Nimbus attended the release review.", "2026-01-04")
    orion_migrates(conn)
    assert flagged(find_impacts(conn)) == [ids["nimbus_node"]]


# ---------------- attribute-specific ----------------

def test_a_change_to_another_upstream_attribute_flags_nothing(direct):
    conn, _ = direct
    note(conn, "Server Orion uses Node.js 20 in production.", "2026-01-04")
    o = note(conn, "On 2026-03-01, Server Orion upgraded Node.js from 20 to 22 in production.", "2026-03-02",
             "SRE Lead", "normal")
    assert kind(o) == ("REPLACE", "supersede")
    report = find_impacts(conn)
    assert len(report.changes) == 1 and report.changes[0].attribute == "nodejs_version"
    assert report.impacts == [], "App Nimbus depends on Server Orion's Python version, not its Node.js version"


def test_each_dependency_watches_only_its_own_attribute(direct):
    conn, ids = direct
    ledger = note(conn, "App Ledger uses Python 3.12 in production.", "2026-01-04").memory_id
    depend(conn, "App Ledger", "node", "Server Orion", "2026-01-05")
    note(conn, "Server Orion uses Node.js 20 in production.", "2026-01-06")
    note(conn, "On 2026-03-01, Server Orion upgraded Node.js from 20 to 22 in production.", "2026-03-02",
         "SRE Lead", "normal")
    assert flagged(find_impacts(conn)) == [ledger]                   # not App Nimbus (it watches Python)
    orion_migrates(conn, "2026-03-03")
    assert flagged(find_impacts(conn)) == sorted([ledger, ids["nimbus_node"]])


# ---------------- multi-hop ----------------

def test_a_change_reaches_entities_two_and_three_hops_away(direct):
    conn, ids = direct
    ledger = note(conn, "App Ledger's database host is db-ledger-01.", "2026-01-04").memory_id
    dep2 = depend(conn, "App Ledger", "python", "App Nimbus", "2026-01-05").memory_id
    portal = note(conn, "App Portal uses Node.js 20 in production.", "2026-01-06").memory_id
    dep3 = depend(conn, "App Portal", "python", "App Ledger", "2026-01-07").memory_id
    orion_migrates(conn)
    report = find_impacts(conn)
    by_memory = {i.memory_id: i for i in report.impacts}
    assert sorted(by_memory) == sorted([ids["nimbus_node"], ledger, portal])
    assert by_memory[ledger].path == ["Server Orion", "App Nimbus", "App Ledger"]
    assert by_memory[ledger].dependency_ids == [ids["dep"], dep2] and by_memory[ledger].hops == 2
    assert by_memory[portal].hops == 3
    assert (f"App Ledger depends on Server Orion for its Python version through App Nimbus "
            f"(App Ledger → App Nimbus → Server Orion; dependencies M{dep2}, M{ids['dep']})") in by_memory[ledger].reason
    assert (f"App Portal depends on Server Orion for its Python version through App Nimbus, App Ledger "
            f"(App Portal → App Ledger → App Nimbus → Server Orion; dependencies M{dep3}, M{dep2}, "
            f"M{ids['dep']})") in by_memory[portal].reason


def test_every_hop_must_watch_the_changed_attribute(direct):
    conn, ids = direct
    note(conn, "App Ledger uses Python 3.12 in production.", "2026-01-04")
    depend(conn, "App Ledger", "db", "App Nimbus", "2026-01-05")     # Ledger watches Nimbus's database host
    orion_migrates(conn)
    assert flagged(find_impacts(conn)) == [ids["nimbus_node"]]


# ---------------- several upstream entities ----------------

def test_several_upstream_dependencies_each_give_their_own_reason(direct):
    conn, ids = direct
    note(conn, "Server Vega uses Python 3.10 in production.", "2026-01-04")
    o = depend(conn, "App Nimbus", "python", "Server Vega", "2026-01-05")
    assert kind(o) == ("COEXIST", "multi_value")
    note(conn, "On 2026-03-01, Server Vega migrated to Python 3.12 in production.", "2026-03-02", "SRE Lead", "normal")
    reasons = revalidation_reasons(conn)
    assert list(reasons) == [ids["nimbus_node"]] and len(reasons[ids["nimbus_node"]]) == 1
    assert "Server Vega's Python version" in reasons[ids["nimbus_node"]][0]
    orion_migrates(conn, "2026-03-03")
    reasons = revalidation_reasons(conn)[ids["nimbus_node"]]
    assert len(reasons) == 2
    assert {r.split("'")[0] for r in reasons} == {"Revalidation: Server Vega", "Revalidation: Server Orion"}


def test_successive_changes_of_one_upstream_are_each_listed(direct):
    conn, ids = direct
    orion_migrates(conn)
    note(conn, "On 2026-04-01, Server Orion migrated to Python 3.13 in production.", "2026-04-02", "SRE Lead",
         "normal")
    report = find_impacts(conn)
    assert [i.change.new_value for i in report.impacts] == ["3.12", "3.13"]
    assert len(report.reasons()[ids["nimbus_node"]]) == 2


# ---------------- self-dependencies and cycles ----------------

def test_a_self_dependency_is_ignored_and_reported(conn):
    note(conn, "App Nimbus uses Python 3.11 in production.", "2026-01-01")
    note(conn, "App Nimbus uses Node.js 22 in production.", "2026-01-02")
    dep = depend(conn, "App Nimbus", "python", "app-nimbus", "2026-01-03").memory_id
    note(conn, "On 2026-03-01, App Nimbus migrated to Python 3.12 in production.", "2026-03-02", "SRE Lead", "normal")
    report = find_impacts(conn)
    assert report.edges == [] and report.impacts == []
    assert [(i.memory_id, i.reason) for i in report.ignored] == [
        (dep, "An entity cannot depend on itself; this record is ignored.")]


def test_a_two_entity_cycle_terminates_and_never_flags_the_changed_entity(direct):
    conn, ids = direct
    orion_node = note(conn, "Server Orion uses Node.js 20 in production.", "2026-01-04").memory_id
    depend(conn, "Server Orion", "python", "App Nimbus", "2026-01-05")     # Orion <-> Nimbus
    ledger = note(conn, "App Ledger uses Node.js 20 in production.", "2026-01-06").memory_id
    depend(conn, "App Ledger", "python", "App Nimbus", "2026-01-07")
    orion_migrates(conn)
    report = find_impacts_within(conn)
    assert flagged(report) == sorted([ids["nimbus_node"], ledger])
    assert orion_node not in flagged(report)
    assert len(report.impacts) == 2, "each memory is reached once, by the shortest path"


def test_a_three_entity_cycle_reaches_each_entity_once(conn):
    a = note(conn, "App Alpha uses Python 3.11 in production.", "2026-01-01").memory_id
    b = note(conn, "App Beta uses Node.js 20 in production.", "2026-01-02").memory_id
    c = note(conn, "App Gamma uses Node.js 20 in production.", "2026-01-03").memory_id
    depend(conn, "App Beta", "python", "App Alpha", "2026-01-04")
    depend(conn, "App Gamma", "python", "App Beta", "2026-01-05")
    depend(conn, "App Alpha", "python", "App Gamma", "2026-01-06")           # Alpha -> Gamma -> Beta -> Alpha
    note(conn, "On 2026-03-01, App Alpha migrated to Python 3.12 in production.", "2026-03-02", "SRE Lead", "normal")
    report = find_impacts_within(conn)
    assert flagged(report) == sorted([b, c]) and a not in flagged(report)
    assert {i.memory_id: i.hops for i in report.impacts} == {b: 1, c: 2}


# ---------------- inactive dependency records ----------------

def test_an_ended_dependency_no_longer_carries_changes(direct):
    conn, ids = direct
    o = depend(conn, "App Nimbus", "python", "Server Orion", "2026-02-01", source="SRE Lead", trust="normal",
               text="App Nimbus no longer depends on Server Orion for its Python version.")
    assert kind(o) == ("REVIEW", "negated")
    resolve_review(conn, o.memory_id, "end_current")
    assert conn.execute("SELECT status FROM memories WHERE id = ?", (ids["dep"],)).fetchone()[0] == "historical"
    orion_migrates(conn)
    report = find_impacts(conn)
    assert report.edges == [] and report.impacts == []


def test_rejected_and_pending_dependencies_carry_nothing(conn):
    note(conn, "Server Orion uses Python 3.11 in production.", "2026-01-01")
    nimbus = note(conn, "App Nimbus uses Node.js 22 in production.", "2026-01-02").memory_id
    pending = depend(conn, "App Nimbus", "python", "Server Orion", "2026-01-03", source="Random Blog",
                     trust="unverified")
    assert kind(pending) == ("REVIEW", "unverified_new")
    note(conn, "App Ledger uses Node.js 20 in production.", "2026-01-04")
    depend(conn, "App Ledger", "python", "Server Vega", "2026-01-05")
    rejected = depend(conn, "App Ledger", "python", "Server Orion", "2026-01-06", source="Random Blog",
                      trust="unverified")
    assert kind(rejected) == ("REJECT", "low_credibility")
    orion_migrates(conn)
    report = find_impacts(conn)
    assert report.impacts == [] and nimbus not in flagged(report)
    assert {e.memory_id for e in report.edges}.isdisjoint({pending.memory_id, rejected.memory_id})


def test_a_superseded_downstream_memory_is_not_flagged_but_its_replacement_is_checked(direct):
    conn, ids = direct
    newer = note(conn, "On 2026-02-01, App Nimbus upgraded Node.js from 22 to 24 in production.", "2026-02-02",
                 "SRE Lead", "normal").memory_id
    orion_migrates(conn)
    assert flagged(find_impacts(conn)) == [newer]                    # the historical 22 is not flagged


def test_an_unknown_upstream_name_is_reported_not_guessed(direct):
    conn, _ = direct
    dep = depend(conn, "App Nimbus", "db", "Server Ghost", "2026-01-04").memory_id
    report = find_impacts(conn)
    assert [i.memory_id for i in report.ignored] == [dep]
    assert "No memory exists about 'Server Ghost'" in report.ignored[0].reason


# ---------------- scopes ----------------

def test_a_dependency_in_another_environment_is_not_affected(conn):
    note(conn, "Server Orion uses Python 3.11 in production.", "2026-01-01")
    nimbus = note(conn, "App Nimbus uses Node.js 22 in staging.", "2026-01-02").memory_id
    depend(conn, "App Nimbus", "python", "Server Orion", "2026-01-03", scope="staging")
    orion_migrates(conn)
    assert find_impacts(conn).impacts == []
    assert nimbus not in flagged(find_impacts(conn))


def test_a_production_dependency_flags_production_and_general_memories_only(conn):
    note(conn, "Server Orion uses Python 3.11 in production.", "2026-01-01")
    prod = note(conn, "App Nimbus uses Node.js 22 in production.", "2026-01-02").memory_id
    staging = note(conn, "App Nimbus uses Node.js 20 in staging.", "2026-01-03").memory_id
    general = note(conn, "App Nimbus's database host is db-nimbus-01.", "2026-01-04").memory_id
    depend(conn, "App Nimbus", "python", "Server Orion", "2026-01-05", scope="production")
    orion_migrates(conn)
    assert flagged(find_impacts(conn)) == sorted([prod, general])
    assert staging not in flagged(find_impacts(conn))


# ---------------- confirmation and kinds of change ----------------

def test_confirming_evidence_clears_only_that_memory(direct):
    conn, ids = direct
    other = note(conn, "App Nimbus's database host is db-nimbus-01.", "2026-01-04").memory_id
    orion_migrates(conn)
    assert flagged(find_impacts(conn)) == sorted([ids["nimbus_node"], other])
    o = note(conn, "App Nimbus uses Node.js 22 in production.", "2026-03-05", "Config Scanner", "verified")
    assert kind(o) == ("MODIFY", "reinforce") and o.memory_id == ids["nimbus_node"]
    assert flagged(find_impacts(conn)) == [other]


def test_a_contradicting_claim_does_not_clear_a_flag(direct):
    conn, ids = direct
    orion_migrates(conn)
    o = note(conn, "App Nimbus uses Node.js 21 in production.", "2026-03-05", "Team Chat", "normal")
    assert kind(o) == ("REVIEW", "conflict")
    assert flagged(find_impacts(conn)) == [ids["nimbus_node"]]


def test_a_memory_recorded_after_the_change_is_not_flagged(direct):
    conn, ids = direct
    orion_migrates(conn)
    later = note(conn, "App Nimbus's database host is db-nimbus-01.", "2026-03-10").memory_id
    assert flagged(find_impacts(conn)) == [ids["nimbus_node"]]
    assert later not in flagged(find_impacts(conn))


def test_refinement_correction_and_ending_are_changes_date_correction_is_not(conn):
    orion = note(conn, "Server Orion uses Python 3.11 in production.", "2026-01-01").memory_id
    nimbus = note(conn, "App Nimbus uses Node.js 22 in production.", "2026-01-02").memory_id
    depend(conn, "App Nimbus", "python", "Server Orion", "2026-01-03")
    refined = note(conn, "Server Orion uses Python 3.11.7 in production.", "2026-02-01")
    assert kind(refined) == ("MODIFY", "refine")
    corrected = note(conn, "Correction: Server Orion uses Python 3.12 in production.", "2026-02-02", "SRE Lead",
                     "normal")
    assert kind(corrected) == ("REPLACE", "correction")
    negated = note(conn, "Server Orion is not running Python 3.12 in production anymore.", "2026-02-03",
                   "SRE Lead", "normal")
    resolve_review(conn, negated.memory_id, "end_current")
    report = find_impacts(conn)
    assert [c.change for c in report.changes] == ["refined", "corrected", "ended"]
    assert [i.memory_id for i in report.impacts] == [nimbus] * 3
    texts = [i.reason for i in report.impacts]
    assert f"was refined from 3.11 [M{orion}] to 3.11.7" in texts[0]
    assert "was corrected from 3.11.7" in texts[1]
    assert "ended: 3.12" in texts[2] and "is no longer current" in texts[2]


def test_a_date_correction_alone_flags_nothing(conn):
    note(conn, "Server Pyxis uses Python 3.12 in production.", "2026-01-01")
    note(conn, "App Nimbus uses Node.js 22 in production.", "2026-01-02")
    depend(conn, "App Nimbus", "python", "Server Pyxis", "2026-01-03")
    o = note(conn, "Correction: Server Pyxis's production Python 3.12 actually started on 2025-12-01, not later.",
             "2026-01-10", "SRE Lead", "normal")
    assert kind(o) == ("MODIFY", "date_correction")
    assert upstream_changes(conn) == [] and find_impacts(conn).impacts == []


# ---------------- explanations, confidence, read-only ----------------

def test_every_impact_is_explained(direct):
    conn, ids = direct
    note(conn, "App Ledger uses Node.js 20 in production.", "2026-01-04")
    depend(conn, "App Ledger", "python", "App Nimbus", "2026-01-05")
    orion_migrates(conn)
    report = find_impacts(conn)
    assert len(report.impacts) == 2
    for i in report.impacts:
        assert i.reason.startswith("Revalidation: Server Orion's Python version (production) changed from 3.11")
        assert "to 3.12" in i.reason and i.entity in i.reason
        assert all(f"M{d}" in i.reason for d in i.dependency_ids)
        assert f"last confirmed on {i.last_confirmed[:10]}, before that change" in i.reason


def test_reasons_plug_into_the_confidence_engine(direct):
    conn, ids = direct
    note(conn, "App Nimbus uses Node.js 22 in production.", "2026-01-04", "Config Scanner", "verified")
    assert assess(conn, ids["nimbus_node"]).label != NEEDS_ATTENTION
    orion_migrates(conn)
    reasons = revalidation_reasons(conn)
    a = assess_many(conn, [ids["nimbus_node"]], revalidation=reasons)[ids["nimbus_node"]]
    assert a.label == NEEDS_ATTENTION
    assert a.revalidation == reasons[ids["nimbus_node"]]             # no doubled "Revalidation:" prefix
    assert a.reasons[0].startswith("Revalidation: Server Orion's Python version")
    assert assess(conn, ids["nimbus_node"]).label != NEEDS_ATTENTION  # without the reasons: unchanged


def test_unaffected_memories_keep_their_label(direct):
    conn, ids = direct
    unrelated = note(conn, "Server Vega uses Python 3.10 in production.", "2026-01-04").memory_id
    orion_migrates(conn)
    found = assess_many(conn, [unrelated], revalidation=revalidation_reasons(conn))
    assert found[unrelated].label == SUPPORTED


def test_detection_never_writes(direct):
    conn, _ = direct
    orion_migrates(conn)
    token, changes = state_token(conn), conn.total_changes
    counts = {t: conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
              for t in ("decisions", "memory_history", "evidence", "memories")}
    find_impacts(conn)
    revalidation_reasons(conn)
    dependency_edges(conn)
    assert state_token(conn) == token and conn.total_changes == changes
    assert counts == {t: conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for t in counts}
