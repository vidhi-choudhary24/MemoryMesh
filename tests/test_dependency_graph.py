"""Dependency edges in the memory graph (Phase 3, step D).

The graph reuses memorymesh.dependency_impact (no second detection) and writes nothing. In-memory
databases for the graph tests; temporary files for the page tests (data/ is never opened). No AI.
"""
import networkx as nx
import pytest
import streamlit as st
import tomllib
from streamlit.testing.v1 import AppTest

from memorymesh import config, db, demo, dependency_impact
from memorymesh.graph import build_graph
from memorymesh.memory import ingest, resolve_review
from memorymesh.preview import state_token
from ui.graph_view import to_dot
from ui.theme import GRAPH_PALETTES

MODES = ("light", "dark")
LABEL = "depends on · Python version"


@pytest.fixture
def conn():
    c = db.connect(":memory:")
    yield c
    c.close()


def note(conn, text, date, source="Ops Wiki", trust="verified"):
    report = ingest(conn, text, source, trust, date, mode="rules")
    assert report.error is None and report.outcomes, (text, report.error)
    return report.outcomes[0].memory_id


def depend(conn, entity, upstream, date, scope=None, text=None, source="Ops Wiki", trust="verified"):
    report = ingest(conn, text or f"{entity} depends on {upstream} for its Python version.", source, trust, date,
                    mode="demo", demo_claims=[{"entity": entity, "attribute": "depends_on_python_version",
                                               "value": upstream, "scope": scope}])
    assert report.error is None
    return report.outcomes[0]


def entity_id(conn, name):
    return conn.execute("SELECT id FROM entities WHERE name = ?", (name,)).fetchone()[0]


def dependency_edges(graph):
    return {(a, b): d for a, b, d in graph.edges(data=True) if d.get("kind") == "depends_on"}


def migrate(conn, date="2026-03-02"):
    return note(conn, "On 2026-03-01, Server Orion migrated to Python 3.12 in production.", date, "SRE Lead", "normal")


@pytest.fixture
def built(conn):
    ids = {"orion": note(conn, "Server Orion uses Python 3.11 in production.", "2026-01-01"),
           "node": note(conn, "App Nimbus uses Node.js 22 in production.", "2026-01-02"),
           "dep": depend(conn, "App Nimbus", "Server Orion", "2026-01-03").memory_id}
    return conn, ids


# ---------------- the DEPENDS_ON edge ----------------

def test_a_dependency_is_a_visible_depends_on_edge(built):
    conn, ids = built
    graph = build_graph(conn)
    edges = dependency_edges(graph)
    assert list(edges) == [(f"M{ids['dep']}", f"M{ids['orion']}")]
    data = edges[(f"M{ids['dep']}", f"M{ids['orion']}")]
    assert data["label"] == LABEL and data["upstream"] == "Server Orion" and data["dependency_id"] == ids["dep"]
    for mode in MODES:
        colour = GRAPH_PALETTES[mode]["dependency"]
        assert (f'"M{ids["dep"]}" -> "M{ids["orion"]}" [label="  {LABEL}  ", style=bold, color="{colour}", '
                f'fontcolor="{colour}", arrowhead=vee];') in to_dot(graph, mode)


def test_source_is_the_downstream_dependency_and_destination_the_upstream_value(built):
    conn, ids = built
    graph = build_graph(conn)
    nimbus, orion = f"E{entity_id(conn, 'App Nimbus')}", f"E{entity_id(conn, 'Server Orion')}"
    (source, target), = dependency_edges(graph)
    assert graph.has_edge(nimbus, source)                            # the dependency belongs to App Nimbus
    assert graph.has_edge(orion, target)                             # it points at a value of Server Orion
    assert graph.edges[orion, target]["label"] == "Python version"
    assert graph.nodes[source]["label"].startswith(f"M{ids['dep']}: Server Orion")


def test_without_a_current_upstream_value_the_edge_points_at_the_upstream_entity(conn):
    note(conn, "App Nimbus uses Node.js 22 in production.", "2026-01-01")
    ledger_dep = depend(conn, "App Ledger", "App Nimbus", "2026-01-02").memory_id   # Nimbus has no Python value
    graph = build_graph(conn)
    assert list(dependency_edges(graph)) == [(f"M{ledger_dep}", f"E{entity_id(conn, 'App Nimbus')}")]


# ---------------- historical edges unchanged ----------------

@pytest.mark.parametrize("mode", MODES)
def test_historical_edges_keep_their_styling_and_the_dependency_follows_the_current_value(built, mode):
    conn, ids = built
    new = migrate(conn)
    graph = build_graph(conn)
    assert graph.edges[f"M{new}", f"M{ids['orion']}"] == {"label": "replaced", "style": "dashed"}
    muted = GRAPH_PALETTES[mode]["muted"]
    assert f'"M{new}" -> "M{ids["orion"]}" [label="  replaced  ", style=dashed, color="{muted}"];' in to_dot(graph, mode)
    assert list(dependency_edges(graph)) == [(f"M{ids['dep']}", f"M{new}")]    # not the historical 3.11


def test_corrected_and_ended_edges_are_unchanged(conn):
    old = note(conn, "Server Lyra uses Python 3.10 in production.", "2026-01-01")
    fixed = note(conn, "Correction: Server Lyra uses Python 3.11 in production.", "2026-01-02", "SRE Lead", "normal")
    negated = ingest(conn, "Server Lyra is not running Python 3.11 in production anymore.", "SRE Lead", "normal",
                     "2026-01-03", mode="rules").outcomes[0].memory_id
    resolve_review(conn, negated, "end_current")
    graph = build_graph(conn)
    assert graph.edges[f"M{fixed}", f"M{old}"] == {"label": "corrected", "style": "dashed"}
    assert graph.edges[f"M{negated}", f"M{fixed}"] == {"label": "ended", "style": "dashed"}
    assert dependency_edges(graph) == {}


# ---------------- several dependencies, cycles, self, missing ----------------

def test_multiple_dependencies_each_get_an_edge(built):
    conn, ids = built
    vega = note(conn, "Server Vega uses Python 3.10 in production.", "2026-01-04")
    second = depend(conn, "App Nimbus", "Server Vega", "2026-01-05").memory_id
    assert set(dependency_edges(build_graph(conn))) == {(f"M{ids['dep']}", f"M{ids['orion']}"),
                                                         (f"M{second}", f"M{vega}")}


def test_a_dependency_cycle_is_drawn_without_breaking(built):
    conn, ids = built
    nimbus_py = note(conn, "App Nimbus uses Python 3.12 in production.", "2026-01-04")
    back = depend(conn, "Server Orion", "App Nimbus", "2026-01-05").memory_id         # Orion <-> Nimbus
    migrate(conn)
    graph = build_graph(conn)
    assert (f"M{back}", f"M{nimbus_py}") in dependency_edges(graph)
    assert len(dependency_edges(graph)) == 2
    for mode in MODES:
        assert to_dot(graph, mode).count("arrowhead=vee") == 2


def test_a_self_dependency_is_shown_but_never_linked(conn):
    note(conn, "App Nimbus uses Python 3.11 in production.", "2026-01-01")
    own = depend(conn, "App Nimbus", "app-nimbus", "2026-01-02").memory_id
    graph = build_graph(conn)
    assert dependency_edges(graph) == {}
    assert graph.nodes[f"M{own}"]["note"] == "ignored: depends on itself"
    assert "(ignored: depends on itself)" in to_dot(graph)


def test_a_missing_upstream_entity_is_shown_but_never_linked(built):
    conn, _ = built
    ghost = depend(conn, "App Nimbus", "Server Ghost", "2026-01-04").memory_id
    graph = build_graph(conn)
    assert graph.nodes[f"M{ghost}"]["note"] == "upstream not in memory"
    assert not any(d.get("label") == "Server Ghost" for _, d in graph.nodes(data=True))
    assert all(a != f"M{ghost}" for a, _ in dependency_edges(graph))
    assert "(upstream not in memory)" in to_dot(graph, "dark")


# ---------------- no dependencies: the graph is exactly as before ----------------

def test_without_dependencies_the_graph_is_the_existing_one():
    c = db.connect(":memory:")
    for event in demo.load_events():
        demo.run_event(c, event)
    graph = build_graph(c)
    rows = c.execute("SELECT m.id, m.entity_id, m.attribute FROM memories m").fetchall()
    replaced = c.execute("SELECT memory_id, related_memory_id FROM decisions WHERE decision IN ('REPLACE', 'MODIFY') "
                         "AND related_memory_id IS NOT NULL AND memory_id != related_memory_id").fetchall()
    expected_edges = ({(f"E{r['entity_id']}", f"M{r['id']}") for r in rows}
                      | {(f"M{d[0]}", f"M{d[1]}") for d in replaced})
    assert set(graph.edges) == expected_edges
    assert set(graph.nodes) == {f"M{r['id']}" for r in rows} | {f"E{r['entity_id']}" for r in rows}
    assert not any(d.get("note") or d.get("revalidate") for _, d in graph.nodes(data=True))
    for mode in MODES:
        dot = to_dot(graph, mode)
        assert "depends on" not in dot and "Needs revalidation" not in dot and "arrowhead=vee" not in dot
        assert "penwidth=2.6" not in dot and GRAPH_PALETTES[mode]["dependency"] not in dot
    c.close()


# ---------------- filtering and past values ----------------

def test_filtering_by_the_downstream_entity_still_shows_what_it_depends_on(built):
    conn, ids = built
    graph = build_graph(conn, entity="App Nimbus")
    orion = f"E{entity_id(conn, 'Server Orion')}"
    assert list(dependency_edges(graph)) == [(f"M{ids['dep']}", orion)]
    assert graph.nodes[orion] == {"label": "Server Orion", "kind": "entity"}
    assert f"M{ids['orion']}" not in graph                            # Orion's memories stay filtered out


def test_filtering_by_another_entity_shows_no_dependency_of_others(built):
    conn, _ = built
    assert dependency_edges(build_graph(conn, entity="Server Orion")) == {}


def test_an_ended_dependency_is_a_past_value_with_no_edge(built):
    conn, ids = built
    o = depend(conn, "App Nimbus", "Server Orion", "2026-02-01", source="SRE Lead", trust="normal",
               text="App Nimbus no longer depends on Server Orion for its Python version.")
    resolve_review(conn, o.memory_id, "end_current")
    with_past = build_graph(conn, include_inactive=True)
    assert f"M{ids['dep']}" in with_past and dependency_edges(with_past) == {}
    assert f"M{ids['dep']}" not in build_graph(conn, include_inactive=False)


def test_hidden_past_values_keep_current_dependency_edges(built):
    conn, ids = built
    new = migrate(conn)
    graph = build_graph(conn, include_inactive=False)
    assert f"M{ids['orion']}" not in graph and list(dependency_edges(graph)) == [(f"M{ids['dep']}", f"M{new}")]


# ---------------- revalidation ----------------

def test_impacted_memories_are_marked_for_revalidation(built):
    conn, ids = built
    migrate(conn)
    graph = build_graph(conn)
    node = graph.nodes[f"M{ids['node']}"]
    assert node["revalidate"] is True
    assert node["revalidation"] == dependency_impact.revalidation_reasons(conn)[ids["node"]]
    assert [n for n, d in graph.nodes(data=True) if d.get("revalidate")] == [f"M{ids['node']}"]
    for mode in MODES:
        p = GRAPH_PALETTES[mode]
        line = next(l for l in to_dot(graph, mode).splitlines() if l.startswith(f'  "M{ids["node"]}" ['))
        assert "Active\\nNeeds revalidation" in line
        assert f'color="{p["status"]["pending_review"]}"' in line and "penwidth=2.6" in line


def test_the_mark_clears_when_the_memory_is_confirmed_again(built):
    conn, ids = built
    migrate(conn)
    note(conn, "App Nimbus uses Node.js 22 in production.", "2026-03-05", "Config Scanner", "verified")
    assert not build_graph(conn).nodes[f"M{ids['node']}"].get("revalidate")


def test_building_the_graph_runs_one_detection_and_never_writes(built, monkeypatch):
    conn, _ = built
    migrate(conn)
    calls = {"find_impacts": 0, "dependency_edges": 0}
    for name in calls:                           # count the real calls, including find_impacts' own internal read
        real = getattr(dependency_impact, name)

        def counted(c, _real=real, _name=name):
            calls[_name] += 1
            return _real(c)
        monkeypatch.setattr(dependency_impact, name, counted)
    token, changes = state_token(conn), conn.total_changes
    graph = build_graph(conn)
    assert calls == {"find_impacts": 1, "dependency_edges": 1}
    assert dependency_edges(graph) and any(d.get("revalidate") for _, d in graph.nodes(data=True))
    assert state_token(conn) == token and conn.total_changes == changes


def test_scopes_connect_each_dependency_to_the_compatible_upstream_values(conn):
    orion_prod = note(conn, "Server Orion uses Python 3.11 in production.", "2026-01-01")
    orion_staging = note(conn, "Server Orion uses Python 3.10 in staging.", "2026-01-02")
    vega_staging = note(conn, "Server Vega uses Python 3.9 in staging.", "2026-01-03")
    general = depend(conn, "App Nimbus", "Server Orion", "2026-01-04").memory_id
    staging = depend(conn, "App Ledger", "Server Orion", "2026-01-05", scope="staging").memory_id
    production = depend(conn, "App Ledger", "Server Vega", "2026-01-06", scope="production").memory_id
    new_prod = migrate(conn, "2026-03-02")                            # production 3.11 -> 3.12
    edges = set(dependency_edges(build_graph(conn)))
    assert edges == {
        (f"M{general}", f"M{orion_staging}"), (f"M{general}", f"M{new_prod}"),    # general: every environment
        (f"M{staging}", f"M{orion_staging}"),                                       # staging: staging only
        (f"M{production}", f"E{entity_id(conn, 'Server Vega')}"),                   # no production value: entity
    }
    assert not any(b in (f"M{orion_prod}", f"M{vega_staging}") for _, b in edges)  # never historical or other scope


# ---------------- theme ----------------

def _luminance(hex_colour):
    channels = [int(hex_colour[i:i + 2], 16) / 255 for i in (1, 3, 5)]
    r, g, b = [c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4 for c in channels]
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def _contrast(a, b):
    la, lb = sorted((_luminance(a), _luminance(b)), reverse=True)
    return (la + 0.05) / (lb + 0.05)


@pytest.mark.parametrize("mode", MODES)
def test_dependency_colour_is_the_theme_blue_and_readable_in_each_mode(built, mode):
    conn, _ = built
    theme = tomllib.loads((config.ROOT / ".streamlit" / "config.toml").read_text(encoding="utf-8"))["theme"][mode]
    colour = GRAPH_PALETTES[mode]["dependency"]
    assert colour == theme["blueColor"]
    assert _contrast(colour, theme["backgroundColor"]) >= 4.5
    other = GRAPH_PALETTES["dark" if mode == "light" else "light"]["dependency"]
    assert other not in to_dot(build_graph(conn), mode)


# ---------------- the Connections page ----------------

@pytest.fixture
def page(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DB_PATH", tmp_path / "real.db")
    monkeypatch.setattr(config, "DEMO_DB_PATH", tmp_path / "demo.db")

    def open_page(fill=True):
        if fill:
            c = db.connect(config.DB_PATH)
            note(c, "Server Orion uses Python 3.11 in production.", "2026-01-01")
            note(c, "App Nimbus uses Node.js 22 in production.", "2026-01-02")
            depend(c, "App Nimbus", "Server Orion", "2026-01-03")
            migrate(c)
            c.close()
        st.cache_resource.clear()
        at = AppTest.from_file(str(config.ROOT / "app.py"), default_timeout=60).run()
        at.switch_page("app_pages/graph.py").run()
        return at

    yield open_page
    st.cache_resource.clear()


def chart(at) -> str:
    return at.get("graphviz_chart")[0].proto.spec


def test_connections_page_draws_dependencies_and_revalidation(page):
    at = page()
    assert not at.exception
    dot = chart(at)
    assert f"{LABEL}" in dot and "arrowhead=vee" in dot and "Needs revalidation" in dot
    legend = " ".join(m.value for m in at.markdown)
    assert "*depends on*" in legend and "*Needs revalidation*" in legend
    at.selectbox[0].set_value("App Nimbus").run()                    # the entity filter still works
    assert not at.exception and "Server Orion" in chart(at) and "M1:" not in chart(at)


def test_connections_page_with_empty_memory_is_unchanged(page):
    at = page(fill=False)
    assert not at.exception and at.get("graphviz_chart") == []
    assert any("Memory is empty" in m.value for m in at.markdown)
