"""Stage 4C: trace() reports current impacts exactly as find_impacts() does, plus the memories a change
reached that were confirmed again since, with the confirmations actually stored. Read-only.

In-memory databases only. Every test ends with dependency_reference.assert_equivalent(): the frozen
pre-4C detection, find_impacts() and trace() agree field by field and in order.
"""
import pytest

from memorymesh import confidence, db, dependency_impact, dependency_scenario as scenario
from memorymesh.dependency_impact import (Reached, Trace, change_outcomes, find_impacts, revalidation_reasons,
                                          trace)
from memorymesh.graph import build_graph
from memorymesh.memory import ingest, open_reviews, resolve_review
from memorymesh.preview import state_token

from dependency_reference import assert_equivalent, reference_find_impacts

ATTR = {"python": "depends_on_python_version", "db": "depends_on_database_host"}
CHANGE = "2026-03-02"                     # when the upstream change in these tests is received


@pytest.fixture
def conn():
    c = db.connect(":memory:")
    yield c
    assert_equivalent(c)
    c.close()


def note(conn, text, date, source="Ops Wiki", trust="verified"):
    report = ingest(conn, text, source, trust, date, mode="rules")
    assert report.error is None and report.outcomes, (text, report.error)
    return report.outcomes[0]


def fact(conn, text, date="2026-01-04", **kw) -> int:
    return note(conn, text, date, **kw).memory_id


def depend(conn, entity, upstream, date="2026-01-05", scope=None, kind="python") -> int:
    report = ingest(conn, f"{entity} depends on {upstream}.", "Ops Wiki", "verified", date, mode="demo",
                    demo_claims=[{"entity": entity, "attribute": ATTR[kind], "value": upstream, "scope": scope}])
    assert report.error is None and report.outcomes, report.error
    return report.outcomes[0].memory_id


def migrate(conn, entity, version="3.12", scope="production", date=CHANGE):
    return note(conn, f"On 2026-03-01, {entity} migrated to Python {version} in {scope}.", date, "SRE Lead", "normal")


def acts(conn, upto):
    check = scenario.Checks(lambda line: None)
    for act in (scenario.act1, scenario.act2, scenario.act3)[:upto]:
        act(conn, check)
    assert upto == 0 or check.ok


def flagged(t) -> list:
    return [(i.memory_id, i.hops, i.path) for i in t.impacts]


def reached(items) -> list:
    return [(r.memory_id, r.change.entity, r.hops, r.path, r.basis) for r in items]


# ---------------- paths and hops (1-4) ----------------

@pytest.fixture
def chain(conn):
    ids = {name: fact(conn, f"{name} uses Python 3.11 in production.")
           for name in ("Server Orion", "App Nimbus", "App Ledger", "App Portal")}
    ids["d1"] = depend(conn, "App Nimbus", "Server Orion")
    ids["d2"] = depend(conn, "App Ledger", "App Nimbus")
    ids["d3"] = depend(conn, "App Portal", "App Ledger")
    return conn, ids


def test_one_two_and_three_hops(chain):
    conn, ids = chain
    migrate(conn, "Server Orion")
    t = trace(conn)
    assert isinstance(t, Trace) and t.revalidated == [] and t.recorded_after == []
    assert flagged(t) == [(ids["App Nimbus"], 1, ["Server Orion", "App Nimbus"]),
                          (ids["App Ledger"], 2, ["Server Orion", "App Nimbus", "App Ledger"]),
                          (ids["App Portal"], 3, ["Server Orion", "App Nimbus", "App Ledger", "App Portal"])]
    assert [i.dependency_ids for i in t.impacts] == [[ids["d1"]], [ids["d1"], ids["d2"]],
                                                     [ids["d1"], ids["d2"], ids["d3"]]]


def test_a_diamond_reaches_the_far_subject_once_by_the_shortest_path(conn):
    for name in ("Server Orion", "App Left", "App Right", "App Join"):
        fact(conn, f"{name} uses Python 3.11 in production.")
    left = depend(conn, "App Left", "Server Orion")
    depend(conn, "App Right", "Server Orion")
    join_left = depend(conn, "App Join", "App Left")
    depend(conn, "App Join", "App Right")
    migrate(conn, "Server Orion")
    joins = [i for i in trace(conn).impacts if i.entity == "App Join"]
    assert len(joins) == 1 and joins[0].hops == 2 and joins[0].dependency_ids == [left, join_left]


# ---------------- cycles, ignored links, environments, attributes (5-11) ----------------

def test_a_two_node_cycle(conn):
    fact(conn, "App Alpha uses Python 3.11 in production.")
    beta = fact(conn, "App Beta uses Python 3.11 in production.")
    depend(conn, "App Alpha", "App Beta")
    depend(conn, "App Beta", "App Alpha")
    migrate(conn, "App Alpha")
    assert flagged(trace(conn)) == [(beta, 1, ["App Alpha", "App Beta"])]


def test_a_three_node_cycle(conn):
    ids = {n: fact(conn, f"{n} uses Python 3.11 in production.") for n in ("App A", "App B", "App C")}
    depend(conn, "App B", "App A")
    depend(conn, "App C", "App B")
    depend(conn, "App A", "App C")
    migrate(conn, "App A")
    assert flagged(trace(conn)) == [(ids["App B"], 1, ["App A", "App B"]), (ids["App C"], 2, ["App A", "App B", "App C"])]


def test_self_and_unknown_dependencies_are_ignored_not_traced(conn):
    fact(conn, "Server Orion uses Python 3.11 in production.")
    itself = depend(conn, "Server Orion", "Server Orion")
    unknown = depend(conn, "Server Orion", "Server Nowhere")
    migrate(conn, "Server Orion")
    t = trace(conn)
    assert [i.memory_id for i in t.ignored] == [itself, unknown] and t.edges == []
    assert t.impacts == t.revalidated == t.recorded_after == []
    assert [o.category for o in change_outcomes(t)] == ["unwatched"]


def test_an_environment_mismatch_is_not_followed(conn):
    fact(conn, "Server Orion uses Python 3.11 in production.")
    fact(conn, "App Atlas uses Python 3.11 in staging.")
    depend(conn, "App Atlas", "Server Orion", scope="staging")
    migrate(conn, "Server Orion")
    t = trace(conn)
    assert t.impacts == t.revalidated == [] and [o.category for o in change_outcomes(t)] == ["unwatched"]


def test_a_general_link_carries_the_change_to_matching_environments_only(conn):
    fact(conn, "Server Orion uses Python 3.11 in production.")
    prod = fact(conn, "App Nimbus uses Python 3.11 in production.")
    fact(conn, "App Nimbus uses Node.js 22 in staging.")
    general = fact(conn, "App Nimbus's database host is db-nimbus-01.")
    depend(conn, "App Nimbus", "Server Orion")
    migrate(conn, "Server Orion")
    assert sorted(i.memory_id for i in trace(conn).impacts) == sorted([prod, general])


def test_a_change_to_another_attribute_is_not_followed(conn):
    fact(conn, "Server Orion's database host is db-orion-01.")
    fact(conn, "App Nimbus uses Python 3.11 in production.")
    depend(conn, "App Nimbus", "Server Orion")                         # watches Python, not the database host
    note(conn, "On 2026-03-01, Server Orion's database host changed to db-orion-02.", CHANGE, "SRE Lead", "normal")
    t = trace(conn)
    assert t.impacts == [] and [o.category for o in change_outcomes(t)] == ["unwatched"]


def test_multiple_reasons_for_one_memory(conn):
    acts(conn, 3)
    t = trace(conn)
    assert [(i.memory_id, i.change.memory_id, i.hops) for i in t.impacts] == [(3, 1, 2), (3, 2, 1)]
    assert len(t.reasons()[3]) == 2
    assert reached(t.recorded_after) == [(9, "Server Orion", 1, ["Server Orion", "App Nimbus"], "recorded_after")]


# ---------------- revalidation (13-20) ----------------

def test_a_trusted_restatement_after_the_change_revalidates_that_memory_only(conn):
    acts(conn, 2)
    note(conn, "App Ledger uses Python 3.11 in production.", "2026-03-10", "Me", "normal")
    t = trace(conn)
    assert [i.memory_id for i in t.impacts] == [2]
    assert reached(t.revalidated) == [(3, "Server Orion", 2, ["Server Orion", "App Nimbus", "App Ledger"], "revalidated")]
    item = t.revalidated[0]
    assert item.dependency_ids == [5, 6] and item.recorded_at < CHANGE <= item.last_confirmed
    assert item.revalidated_at.startswith("2026-03-10")                     # stored as received
    assert [(c.kind, c.source, c.trust, c.text) for c in item.confirmations] == \
        [("evidence", "Me", "normal", "App Ledger uses Python 3.11 in production.")]


def test_an_unverified_restatement_does_not_revalidate(conn):
    acts(conn, 2)
    note(conn, "App Ledger uses Python 3.11 in production.", "2026-03-10", "Rumour Mill", "unverified")
    t = trace(conn)
    assert sorted(i.memory_id for i in t.impacts) == [2, 3] and t.revalidated == []


def test_a_confirmation_received_with_the_change_counts(conn):
    """The boundary: confirmed at exactly the change's time counts as confirmed (changed_at <= confirmed)."""
    acts(conn, 2)
    changed_at = trace(conn).changes[0].changed_at
    note(conn, "App Ledger uses Python 3.11 in production.", CHANGE, "Me", "normal")      # same received date
    item = next(r for r in trace(conn).revalidated if r.memory_id == 3)
    assert item.last_confirmed == changed_at == item.revalidated_at
    assert [i.memory_id for i in trace(conn).impacts] == [2]


def test_unverified_evidence_is_never_listed_as_a_confirmation(conn):
    acts(conn, 2)
    note(conn, "App Ledger uses Python 3.11 in production.", "2026-03-08", "Rumour Mill", "unverified")
    note(conn, "App Ledger uses Python 3.11 in production.", "2026-03-10", "Me", "normal")
    item = next(r for r in trace(conn).revalidated if r.memory_id == 3)
    assert [(c.source, c.trust) for c in item.confirmations] == [("Me", "normal")]
    assert item.revalidated_at.startswith("2026-03-10")


def test_a_change_that_flags_one_memory_and_was_revalidated_for_another_is_affecting(conn):
    acts(conn, 2)
    note(conn, "App Ledger uses Python 3.11 in production.", "2026-03-10", "Me", "normal")
    outcome = change_outcomes(trace(conn))[0]
    assert outcome.category == "affecting"
    assert [i.memory_id for i in outcome.impacts] == [2] and [r.memory_id for r in outcome.revalidated] == [3]


def test_a_confirmation_before_the_change_does_not_count(conn):
    acts(conn, 1)
    note(conn, "App Ledger uses Python 3.11 in production.", "2026-02-15", "Me", "normal")   # before the change
    acts_change(conn)
    t = trace(conn)
    assert 3 in [i.memory_id for i in t.impacts] and t.revalidated == []
    note(conn, "App Ledger uses Python 3.11 in production.", "2026-03-11", "Ops Wiki", "verified")
    item = next(r for r in trace(conn).revalidated if r.memory_id == 3)
    assert [c.at[:10] for c in item.confirmations] == ["2026-03-11"]           # only the one after the change


def acts_change(conn):
    key, text, source, trust, date = scenario.UPSTREAM_CHANGE
    note(conn, text, date, source, trust)


def test_several_changes_and_several_confirmations(conn):
    acts(conn, 3)                                                              # Orion (03-02), Nimbus (03-05)
    note(conn, "App Ledger uses Python 3.11 in production.", "2026-03-10", "Me", "normal")
    note(conn, "App Ledger uses Python 3.11 in production.", "2026-03-12", "Ops Wiki", "verified")
    t = trace(conn)
    assert t.impacts == []
    assert sorted((r.memory_id, r.change.memory_id, r.hops) for r in t.revalidated) == [(3, 1, 2), (3, 2, 1)]
    for item in t.revalidated:
        assert [(c.at[:10], c.source) for c in item.confirmations] == [("2026-03-10", "Me"), ("2026-03-12", "Ops Wiki")]
        assert item.revalidated_at.startswith("2026-03-10")
    assert [(o.change.memory_id, o.category) for o in change_outcomes(t)] == [(2, "revalidated"), (1, "revalidated")]


def test_a_reviewer_accepting_the_memory_after_the_change_is_a_confirmation(conn):
    fact(conn, "Server Orion uses Python 3.11 in production.")
    fact(conn, "App Ledger uses Python 3.11 in production.", "2026-01-04")
    note(conn, "App Ledger uses Python 3.10 in production.", "2026-01-06", "Dev Chat", "normal")   # REVIEW/conflict
    pending = [m["id"] for m in open_reviews(conn)]
    assert pending, "the conflicting claim waits for review"
    depend(conn, "App Ledger", "Server Orion")
    migrate(conn, "Server Orion")
    resolve_review(conn, pending[0], "keep_both", "both versions are installed")   # decided now, after the change
    t = trace(conn)
    item = next(r for r in t.revalidated if r.memory_id == pending[0])
    review = [c for c in item.confirmations if c.kind == "review"]
    assert len(review) == 1 and review[0].decision == "COEXIST/human_keep_both" and review[0].source is None
    assert "both versions are installed" in review[0].text


def test_reached_items_without_a_confirmation_record_say_so():
    item = Reached(3, "App Ledger", "python_version", "3.11", "production", None, ["A", "B"], [5], "revalidated",
                   "2026-01-06", "2026-03-10", [])
    assert item.revalidated_at is None and item.hops == 1                       # no date is made up


def test_past_and_ended_memories_are_neither_flagged_nor_revalidated(conn):
    acts(conn, 3)                                                              # M2 (Nimbus 3.11) is now historical
    t = trace(conn)
    every = [i.memory_id for i in t.impacts] + [r.memory_id for r in t.revalidated + t.recorded_after]
    assert 2 not in every and 1 not in every
    assert conn.execute("SELECT status FROM memories WHERE id = 2").fetchone()[0] == "historical"


def test_a_watched_change_with_nothing_to_flag_is_no_impact(conn):
    fact(conn, "Server Orion uses Python 3.11 in production.")
    depend(conn, "App Nimbus", "Server Orion")                                 # App Nimbus has no facts
    migrate(conn, "Server Orion")
    outcome = change_outcomes(trace(conn))[0]
    assert outcome.category == "no_impact" and [e.downstream for e in outcome.watched_by] == ["App Nimbus"]


def test_change_outcomes_in_the_scenario(conn):
    acts(conn, 2)
    assert [(o.change.memory_id, o.category, len(o.impacts)) for o in change_outcomes(trace(conn))] == [(1, "affecting", 2)]
    acts(conn, 0)


# ---------------- backward compatibility (21-25) ----------------

@pytest.mark.parametrize("upto", [0, 1, 2, 3])
def test_trace_and_find_impacts_agree_in_every_scenario_state(conn, upto):
    acts(conn, upto)
    assert_equivalent(conn)
    assert trace(conn).impacts == find_impacts(conn).impacts == reference_find_impacts(conn).impacts


def test_the_scenario_checks_still_pass(conn):
    check = scenario.Checks(lambda line: None)
    scenario.act1(conn, check), scenario.act2(conn, check), scenario.act3(conn, check)
    assert check.ok and len(check.results) == 25


@pytest.mark.parametrize("upto", [2, 3])
def test_graph_marks_and_support_labels_follow_the_same_flags(conn, upto):
    acts(conn, upto)
    reasons = reference_find_impacts(conn).reasons()
    graph = build_graph(conn)
    assert {n for n, d in graph.nodes(data=True) if d.get("revalidate")} == {f"M{m}" for m in reasons}
    ids = [r[0] for r in conn.execute("SELECT id FROM memories WHERE status = 'active'")]
    labels = {m: a.label for m, a in dependency_impact.assess_memories(conn, ids).items()}
    assert labels == {m: a.label for m, a in confidence.assess_many(conn, ids, revalidation=reasons).items()}


@pytest.mark.parametrize("upto", [0, 2, 3])
def test_tracing_writes_nothing(conn, upto):
    acts(conn, upto)
    note(conn, "App Ledger uses Python 3.11 in production.", "2026-03-10", "Me", "normal") if upto else None
    dump, changes, token = "\n".join(conn.iterdump()), conn.total_changes, state_token(conn)
    change_outcomes(trace(conn))
    assert "\n".join(conn.iterdump()) == dump and conn.total_changes == changes and state_token(conn) == token
    assert not conn.in_transaction


def test_revalidation_reasons_are_unchanged(conn):
    acts(conn, 2)
    assert revalidation_reasons(conn) == reference_find_impacts(conn).reasons()
