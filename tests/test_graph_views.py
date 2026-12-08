"""Stage 4F: the graph's views (memorymesh/graph.py, ui/graph_view.py): dependency chains, environments, kinds of
arrows, removed and edited links, explanations and counts. Temporary databases only; rules extraction; no network.

The guided scenario after Act 2: links M5 (App Nimbus -> Server Orion), M6 (App Ledger -> App Nimbus) and M7 (App
Atlas -> Server Orion, staging); Server Orion's Python version 3.11 [M1] was replaced by 3.12 [M8]; M2 (App
Nimbus) and M3 (App Ledger) are flagged.
"""
import contextlib
import time
from unittest import mock

import networkx as nx
import pytest

from memorymesh import db, dependency_manage as dm, dependency_scenario as scenario, graph as g
from memorymesh.dependency_impact import find_impacts
from memorymesh.memory import ingest
from ui.graph_view import to_dot

WHY = "The deployment manifest shows this."
PY = "depends_on_python_version"


@pytest.fixture(autouse=True)
def no_ai():
    with mock.patch("memorymesh.llm.requests.post") as post:
        yield
    assert post.call_count == 0, "no AI request may be made"


@pytest.fixture
def ws(tmp_path):
    path = tmp_path / "workspace.db"
    c = db.connect(path)
    check = scenario.Checks(lambda line: None)
    scenario.act1(c, check)
    scenario.act2(c, check)
    assert check.ok
    yield path, c
    c.close()


@pytest.fixture
def conn(ws):
    return ws[1]


def writer_for(path):
    @contextlib.contextmanager
    def open_writer():
        w = db.connect(path)
        try:
            yield w
        finally:
            w.close()
    return open_writer


def add(c, entity, attribute, value, scope="general", when="2026-04-01"):
    report = ingest(c, f"{entity} {attribute} {value}.", "Platform Team", "verified", when, mode="demo",
                    demo_claims=[{"entity": entity, "attribute": attribute, "value": value, "scope": scope}])
    assert not report.error and len(report.outcomes) == 1
    return report.outcomes[0].memory_id


def ids(c) -> dict:
    return {r["name"]: r["id"] for r in c.execute("SELECT id, name FROM entities")}


def deps(graph) -> set:
    return {(a, b) for a, b, d in graph.edges(data=True) if d.get("kind") == "depends_on"}


def history(graph) -> set:
    return {(a, b, d["label"]) for a, b, d in graph.edges(data=True) if d.get("style") == "dashed"}


def memories(graph) -> set:
    return {n for n, d in graph.nodes(data=True) if d.get("kind") == "memory"}


def snapshot(graph) -> tuple:
    return (list(graph.nodes(data=True)), list(graph.edges(data=True)))


# ---------------- the default view is the graph it always was ----------------
# (reports/default_view_equivalence.py compared these defaults with the pre-4F module on 19 cases, including a
# 1,000-note memory; this pins the result after a Stage 4E removal and edit.)

def test_with_default_choices_the_graph_is_unchanged(ws):
    path, c = ws
    dm.commit_change(writer_for(path), dm.prepare_removal(c, 7, "Platform Team", WHY))
    edited = dm.commit_change(writer_for(path), dm.prepare_edit(c, 5, "App Atlas", None, None, "Platform Team", WHY))
    assert edited.new_link_id == 9
    graph = g.build_graph(c)
    assert [(a, b, d.get("label")) for a, b, d in graph.edges(data=True)] == [
        ("E1", "M1", "Python version"), ("E1", "M8", "Python version"), ("E2", "M2", "Python version"),
        ("E2", "M5", "Depends on (Python version)"), ("E2", "M9", "Depends on (Python version)"),
        ("E3", "M3", "Python version"), ("E3", "M6", "Depends on (Python version)"), ("E4", "M4", "Python version"),
        ("E4", "M7", "Depends on (Python version)"), ("M6", "M2", "depends on · Python version"),
        ("M8", "M1", "replaced"), ("M9", "M5", "edited"), ("M9", "M4", "depends on · Python version")]
    assert [(n, d.get("status"), d["label"].splitlines()[0]) for n, d in graph.nodes(data=True)] == [
        ("E1", None, "Server Orion"), ("M1", "historical", "M1: 3.11"), ("E2", None, "App Nimbus"),
        ("M2", "active", "M2: 3.11"), ("E3", None, "App Ledger"), ("M3", "active", "M3: 3.11"),
        ("E4", None, "App Atlas"), ("M4", "active", "M4: 3.11"), ("M5", "historical", "M5: Server Orion"),
        ("M6", "active", "M6: App Nimbus"), ("M7", "historical", "M7: Server Orion"), ("M8", "active", "M8: 3.12"),
        ("M9", "active", "M9: App Atlas")]
    explicit = g.build_graph(c, focus=g.SUBJECT, scope=None, show_history=True, show_dependencies=True)
    assert snapshot(explicit) == snapshot(graph)
    nimbus = g.build_graph(c, entity="App Nimbus")                     # the original one-subject filter
    assert set(nimbus.nodes) == {"E2", "M2", "M5", "M9", "E4"} and "chain" not in nimbus.graph


def test_the_graph_is_the_same_every_time(conn):
    first = g.build_graph(conn, entity="App Nimbus", focus=g.CHAIN, scope="production")
    for _ in range(3):
        again = g.build_graph(conn, entity="App Nimbus", focus=g.CHAIN, scope="production")
        assert snapshot(again) == snapshot(first) and to_dot(again) == to_dot(first)


def test_an_empty_memory_has_an_empty_graph(tmp_path):
    c = db.connect(tmp_path / "empty.db")
    graph = g.build_graph(c, entity="Nobody", focus=g.CHAIN, scope="staging")
    assert graph.number_of_nodes() == 0 and g.summary(graph) == {
        "subjects": 0, "memories": 0, "marked": 0, "groups": 0, "attribute": 0, "history": 0, "depends_on": 0}
    assert g.dependency_chain(find_impacts(c), 1) == {}
    c.close()


# ---------------- dependency chains ----------------

def test_the_chain_follows_links_both_ways_by_the_fewest_hops(conn):
    e, report = ids(conn), find_impacts(conn)
    assert g.dependency_chain(report, e["App Nimbus"]) == {e["Server Orion"]: (g.UPSTREAM, 1),
                                                           e["App Ledger"]: (g.DOWNSTREAM, 1)}
    assert g.dependency_chain(report, e["App Ledger"]) == {e["App Nimbus"]: (g.UPSTREAM, 1),
                                                           e["Server Orion"]: (g.UPSTREAM, 2)}
    assert g.dependency_chain(report, e["Server Orion"]) == {e["App Nimbus"]: (g.DOWNSTREAM, 1),
                                                             e["App Atlas"]: (g.DOWNSTREAM, 1),
                                                             e["App Ledger"]: (g.DOWNSTREAM, 2)}


def test_the_chain_respects_the_environment_of_each_link(conn):
    e, report = ids(conn), find_impacts(conn)
    assert e["App Atlas"] not in g.dependency_chain(report, e["Server Orion"], "production")   # M7 is staging
    assert e["App Atlas"] in g.dependency_chain(report, e["Server Orion"], "staging")
    assert g.dependency_chain(report, e["Server Orion"], "development") == {e["App Nimbus"]: (g.DOWNSTREAM, 1),
                                                                            e["App Ledger"]: (g.DOWNSTREAM, 2)}


def test_a_loop_ends_and_each_subject_appears_once(conn):
    add(conn, "App Nimbus", PY, "App Ledger")                         # App Nimbus <-> App Ledger
    e = ids(conn)
    chain = g.dependency_chain(find_impacts(conn), e["App Nimbus"])
    assert chain == {e["Server Orion"]: (g.UPSTREAM, 1), e["App Ledger"]: (g.UPSTREAM, 1)}
    graph = g.build_graph(conn, entity="App Nimbus", focus=g.CHAIN)
    assert {f"E{e[n]}" for n in ("App Nimbus", "App Ledger", "Server Orion")} <= set(graph.nodes)
    assert len(deps(graph)) == len(set(deps(graph)))


def test_a_long_chain_and_a_loop_through_it_are_followed_once(tmp_path):
    c = db.connect(tmp_path / "long.db")
    names = [f"Service {i:03d}" for i in range(120)]
    for n in names:
        add(c, n, "python_version", "3.12")
    for a, b in zip(names[1:], names):
        add(c, a, PY, b)                                                # each service depends on the previous one
    add(c, names[0], PY, names[-1])                                     # and the first on the last: one big loop
    e, report = ids(c), find_impacts(c)
    started = time.perf_counter()
    chain = g.dependency_chain(report, e[names[0]])
    assert time.perf_counter() - started < 2
    assert len(chain) == 119 and chain[e[names[1]]] == (g.DOWNSTREAM, 1) and chain[e[names[-1]]] == (g.UPSTREAM, 1)
    assert chain[e[names[60]]][1] == 60 and chain[e[names[61]]] == (g.UPSTREAM, 59)   # the nearer way round
    graph = g.build_graph(c, entity=names[0], focus=g.CHAIN)
    assert g.summary(graph)["subjects"] == 120 and g.summary(graph)["depends_on"] == 120
    c.close()


def test_ended_ignored_and_pending_links_are_never_followed(ws):
    path, c = ws
    e = ids(c)
    assert dm.commit_change(writer_for(path), dm.prepare_removal(c, 5, "Platform Team", WHY)).ok
    add(c, "App Nimbus", "depends_on_nodejs_version", "App Nimbus")    # a self-link: ignored
    add(c, "App Nimbus", "depends_on_database_host", "Server Nowhere")  # an unknown subject: ignored
    with c:                                                             # a link waiting for review
        c.execute("UPDATE memories SET status = 'pending_review' WHERE id = 6")
    chain = g.dependency_chain(find_impacts(c), e["App Nimbus"])
    assert chain == {}                                                  # M5 ended, M6 pending, the rest ignored
    assert g.dependency_chain(find_impacts(c), e["Server Orion"]) == {e["App Atlas"]: (g.DOWNSTREAM, 1)}


def test_focusing_on_a_chain_shows_who_depends_on_the_subject(conn):
    e = ids(conn)
    alone = g.build_graph(conn, entity="App Nimbus")                   # the original filter: dependents hidden
    chained = g.build_graph(conn, entity="App Nimbus", focus=g.CHAIN)
    assert f"E{e['App Ledger']}" not in alone and "M3" not in alone
    assert {"M3", "M6", "M1", "M8"} <= memories(chained) and "M4" not in chained      # App Atlas is not linked
    assert ("M6", "M2") in deps(chained) and ("M5", "M8") in deps(chained)
    assert {n for n, d in chained.nodes(data=True) if d.get("revalidate")} == {"M2", "M3"}
    assert chained.graph["chain"] == {e["Server Orion"]: (g.UPSTREAM, 1), e["App Ledger"]: (g.DOWNSTREAM, 1)}


# ---------------- environments and kinds of arrows ----------------

def test_an_environment_shows_its_own_memories_and_those_for_every_environment(conn):
    rows = {r["id"]: r["scope"] for r in conn.execute("SELECT id, scope FROM memories")}
    for scope in ("production", "staging", "development"):
        shown = {int(n[1:]) for n in memories(g.build_graph(conn, scope=scope))}
        assert shown == {i for i, s in rows.items() if s in (scope, "general")}, scope
    staging = g.build_graph(conn, scope="staging")
    assert ("M7", f"E{ids(conn)['Server Orion']}") in deps(staging)   # no staging value: points at the subject
    assert "M1" not in staging and "M8" not in staging


def test_hidden_kinds_of_arrows_leave_everything_else(conn):
    full = g.build_graph(conn)
    no_history = g.build_graph(conn, show_history=False)
    no_deps = g.build_graph(conn, show_dependencies=False)
    assert history(full) and not history(no_history) and deps(no_history) == deps(full)
    assert deps(full) and not deps(no_deps) and history(no_deps) == history(full)
    for view in (no_history, no_deps):
        assert {n for n, d in view.nodes(data=True) if d.get("revalidate")} == {"M2", "M3"}
        assert memories(view) == memories(full)


def test_hidden_dependency_arrows_still_show_ignored_links(conn):
    own = add(conn, "App Nimbus", "depends_on_nodejs_version", "App Nimbus")
    graph = g.build_graph(conn, show_dependencies=False)
    assert graph.nodes[f"M{own}"]["note"] == "ignored: depends on itself"


# ---------------- removed and edited links ----------------

def test_removed_and_edited_links_say_so(ws):
    path, c = ws
    removed = dm.commit_change(writer_for(path), dm.prepare_removal(c, 7, "Platform Team", WHY))
    edited = dm.commit_change(writer_for(path), dm.prepare_edit(c, 5, "App Atlas", None, None, "Platform Team", WHY))
    graph = g.build_graph(c)
    assert (graph.nodes["M7"]["ended"], graph.nodes["M7"]["ended_by"]) == ("removed", None)
    assert (graph.nodes["M5"]["ended"], graph.nodes["M5"]["ended_by"]) == ("edited", edited.new_link_id)
    assert "ended" not in graph.nodes["M1"] and "ended" not in graph.nodes[f"M{edited.new_link_id}"]
    assert (f"M{edited.new_link_id}", "M5", "edited") in history(graph)
    for mode in ("light", "dark"):
        dot = to_dot(graph, mode)
        line7 = next(l for l in dot.splitlines() if l.startswith('  "M7" ['))
        line5 = next(l for l in dot.splitlines() if l.startswith('  "M5" ['))
        assert "(link removed)" in line7 and f"(link edited, now M{edited.new_link_id})" in line5
        assert dot.count("(link removed)") == 1
    assert removed.ok and "M7" not in g.build_graph(c, include_inactive=False)


def decide(conn, memory_id, related, sub_type, by="human"):
    with conn:
        conn.execute("INSERT INTO decisions (observation_id, memory_id, related_memory_id, decision, sub_type, "
                     "explanation, decided_by, created_at) VALUES (NULL, ?, ?, 'MODIFY', ?, 'x', ?, "
                     "'2026-05-01T00:00:00')", (memory_id, related, sub_type, by))


def test_a_link_ended_by_a_reviewer_is_not_called_removed_or_edited(conn):
    with conn:
        conn.execute("UPDATE memories SET status = 'historical' WHERE id IN (5, 7)")
    decide(conn, 7, None, "human_end")                                 # ended with no newer value
    decide(conn, 6, 5, "human_end")                                    # a newer value ended an older one
    graph = g.build_graph(conn)
    assert "ended" not in graph.nodes["M7"] and "ended" not in graph.nodes["M5"]
    assert ("M6", "M5", "ended") in history(graph)                     # still drawn as an ordinary history arrow


def test_only_a_persons_removal_or_edit_of_a_past_link_is_marked(conn):
    """Malformed or foreign decision records: a removal not decided by a person, or one naming a link that is
    still current, marks nothing."""
    with conn:
        conn.execute("UPDATE memories SET status = 'historical' WHERE id = 7")
    decide(conn, 7, None, "dependency_removed", by="rules")
    decide(conn, 6, None, "dependency_removed")                        # M6 is still current
    decide(conn, 5, 6, "dependency_edited")                            # names a current link as the old one
    graph = g.build_graph(conn)
    assert not [n for n, d in graph.nodes(data=True) if "ended" in d]
    assert "(link" not in to_dot(graph)


# ---------------- robustness ----------------

def test_every_arrow_joins_two_drawn_nodes_and_none_is_doubled(conn):
    add(conn, "App Nimbus", PY, "App Ledger")
    for kwargs in ({}, {"entity": "App Ledger", "focus": g.CHAIN}, {"scope": "staging"}, {"include_inactive": False}):
        graph = g.build_graph(conn, **kwargs)
        assert all(a in graph.nodes and b in graph.nodes for a, b in graph.edges)
        assert isinstance(graph, nx.DiGraph) and not isinstance(graph, nx.MultiDiGraph)


def test_a_decision_naming_a_memory_that_is_not_drawn_adds_no_node(conn):
    graph = g.build_graph(conn, entity="App Nimbus")                   # M8 replaced M1: neither is drawn
    assert "M8" not in graph and "M1" not in graph and not history(graph)


def test_a_malformed_link_is_shown_and_never_followed(conn):
    blank = add(conn, "App Ledger", "depends_on_os_version", "Server  Orion ")
    with conn:
        conn.execute("UPDATE memories SET value = '   ' WHERE id = ?", (blank,))
    graph = g.build_graph(conn, entity="App Ledger", focus=g.CHAIN)
    assert f"M{blank}" in graph and not [e for e in deps(graph) if e[0] == f"M{blank}"]


def test_the_number_of_queries_does_not_grow_with_the_arrows(conn):
    def queries():                       # the graph's own queries; impact detection is counted on its own
        report, n = find_impacts(conn), [0]
        conn.set_trace_callback(lambda statement: n.__setitem__(0, n[0] + 1))
        try:
            with mock.patch.object(g.dependency_impact, "find_impacts", lambda c: report) as patched:
                g.build_graph(conn)
        finally:
            conn.set_trace_callback(None)
        assert patched is not None
        return n[0]
    before = queries()
    for i in range(10):
        add(conn, f"App Extra {i}", PY, "Server Orion")
    assert queries() == before


def test_views_never_write(ws):
    path, c = ws
    before = path.read_bytes()
    for kwargs in ({}, {"entity": "App Nimbus", "focus": g.CHAIN}, {"scope": "staging"}, {"show_history": False},
                   {"show_dependencies": False, "include_inactive": False}):
        graph = g.build_graph(c, **kwargs)
        g.summary(graph)
        for node in graph.nodes:
            g.connections(graph, node)
        to_dot(graph)
    assert path.read_bytes() == before


# ---------------- explanations and counts ----------------

def test_connections_explain_every_arrow_of_a_node(conn):
    graph = g.build_graph(conn)
    e = ids(conn)
    lines = g.connections(graph, "M5")
    assert [(d, k, o) for d, k, o, _ in lines] == [("out", "depends_on", "M8"), ("in", "attribute", f"E{e['App Nimbus']}")]
    assert lines[0][3] == "M5: Server Orion is a dependency link: it relies on M8: 3.12 (Python version) of Server Orion."
    assert lines[1][3] == "M5: Server Orion is a fact about App Nimbus (Depends on (Python version))."
    assert [t for _, k, _, t in g.connections(graph, "M8") if k == "history"] == [
        "M8: 3.12 replaced M1: 3.11: it took over from that value."]
    assert [t for _, k, _, t in g.connections(graph, "M1") if k == "history"] == [
        "M8: 3.12 replaced M1: 3.11: M1: 3.11 is the earlier value."]
    assert [t for _, k, _, t in g.connections(graph, "M8") if k == "depends_on"] == [
        "M5: Server Orion relies on M8: 3.12 (Python version)."]
    assert len(g.connections(graph, f"E{e['App Nimbus']}")) == graph.out_degree(f"E{e['App Nimbus']}") + \
        graph.in_degree(f"E{e['App Nimbus']}")


def test_the_summary_counts_what_is_drawn(conn):
    graph = g.build_graph(conn)
    assert g.summary(graph) == {"subjects": 4, "memories": 8, "marked": 2, "groups": 1, "attribute": 8,
                                "history": 1, "depends_on": 3}
    staging = g.summary(g.build_graph(conn, scope="staging"))
    assert staging["memories"] == 4 and staging["groups"] >= 1
