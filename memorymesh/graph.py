"""Build the memory graph with NetworkX and draw it with Streamlit's built-in Graphviz chart.

Nodes: entities (boxes) and memories (ellipses, coloured by status).
Edges: entity -> memory (labelled with the attribute) and new memory -> old memory
       (labelled 'replaced' or 'corrected') so you can follow how a fact changed.
       Dependencies (memorymesh.dependency_impact): an active dependency memory -> the upstream value it
       relies on (kind 'depends_on'), or -> the upstream entity when no current value of the watched
       attribute is known in a compatible environment (equal scopes, or either is 'general').
       Memories that may need revalidation carry revalidate=True and their reasons.
       Nothing here writes to the database.

Views (Stage 4F), all optional; with the defaults the graph is exactly the one described above:
  focus="chain" with an entity: that subject, every subject it depends on and every subject that depends on it,
       through any number of current dependency links (dependency_chain(); the links are find_impacts()'s own
       edges, so ended, ignored and pending links are never followed; loops end).
  scope: one environment (not 'general'): only memories whose environment is compatible with it, i.e. that
       environment's and those for every environment (dependency_impact._compatible).
  show_history / show_dependencies: hide one kind of arrow (the marks stay).
A past link that a person removed or edited (Stage 4E) carries ended='removed' or 'edited' (and the link that
replaced it). connections() explains one node's arrows; summary() counts the graph.
"""
from collections import deque

import networkx as nx

from . import db, dependency_impact
from .dependency_impact import _compatible
from .normalize import attribute_label

STATUS_COLOURS = {
    "active": "#2e7d32",
    "historical": "#9e9e9e",
    "corrected": "#9e9e9e",
    "pending_review": "#ef6c00",
    "rejected": "#c62828",
}
HISTORY_LABELS = {"correction": "corrected", "human_end": "ended", "dependency_edited": "edited"}
CHAIN = "chain"                 # focus: the subject and its dependency chain
SUBJECT = "subject"             # focus: the subject's own memories only (the original filter)
UPSTREAM, DOWNSTREAM = "upstream", "downstream"


def dependency_chain(report, entity_id: int, scope: str = None) -> dict:
    """{entity id: (direction, hops)} for every subject linked to entity_id through current dependency links,
    upstream (it depends on them) and downstream (they depend on it), by the fewest hops. Breadth-first with a
    visited set per direction, so loops end. Only report.edges are followed (find_impacts(): active links to a
    known subject). With a scope, only links whose environment is compatible with it."""
    up, down = {}, {}
    for edge in report.edges:
        if scope is not None and not _compatible(edge.scope, scope):
            continue
        up.setdefault(edge.downstream_id, set()).add(edge.upstream_id)
        down.setdefault(edge.upstream_id, set()).add(edge.downstream_id)
    found = {}
    for direction, nexts in ((UPSTREAM, up), (DOWNSTREAM, down)):
        seen, queue = {entity_id}, deque([(entity_id, 0)])
        while queue:
            current, hops = queue.popleft()
            for other in sorted(nexts.get(current, ())):
                if other not in seen:
                    seen.add(other)
                    queue.append((other, hops + 1))
                    if other not in found or hops + 1 < found[other][1]:     # in a loop: the nearer way wins
                        found[other] = (direction, hops + 1)
    return found


def _ended_links(conn) -> dict:
    """{link memory id: (how, the link that replaced it or None)} for links a person removed or edited."""
    found = {}
    for d in conn.execute("SELECT memory_id, related_memory_id, sub_type FROM decisions WHERE decided_by = 'human' "
                          "AND sub_type IN ('dependency_removed', 'dependency_edited') ORDER BY id"):
        if d["sub_type"] == "dependency_removed":
            found[d["memory_id"]] = ("removed", None)
        elif d["related_memory_id"] is not None:
            found[d["related_memory_id"]] = ("edited", d["memory_id"])
    return found


def build_graph(conn, include_inactive: bool = True, entity: str = None, *, focus: str = SUBJECT,
                scope: str = None, show_history: bool = True, show_dependencies: bool = True) -> nx.DiGraph:
    graph = nx.DiGraph()
    statuses = None if include_inactive else ("active", "pending_review")
    rows = conn.execute(db.MEMORY_SELECT + " ORDER BY m.id").fetchall()
    report = dependency_impact.find_impacts(conn)    # one detection; it also reads the dependency edges once
    subjects = None                                  # entity ids shown; None = every subject
    if entity:
        ids = {r["entity_id"] for r in rows if r["entity_name"] == entity}
        subjects = set(ids)
        if focus == CHAIN:
            for entity_id in ids:
                chain = dependency_chain(report, entity_id, scope)
                subjects |= set(chain)
                graph.graph["chain"] = {**graph.graph.get("chain", {}), **chain}
    for r in rows:
        if statuses and r["status"] not in statuses:
            continue
        if subjects is not None and r["entity_id"] not in subjects:
            continue
        if scope is not None and not _compatible(r["scope"], scope):
            continue
        e_node = f"E{r['entity_id']}"
        graph.add_node(e_node, label=r["entity_name"], kind="entity")
        scope_line = "" if r["scope"] == "general" else f"\n{r['scope']}"
        value = r["value"] if len(r["value"]) <= 28 else r["value"][:27] + "…"
        graph.add_node(f"M{r['id']}", label=f"M{r['id']}: {value}{scope_line}\n[{r['status']}]",
                       kind="memory", status=r["status"])
        graph.add_edge(e_node, f"M{r['id']}", label=attribute_label(r["attribute"]))
    if show_history:
        for d in conn.execute("SELECT * FROM decisions WHERE decision IN ('REPLACE', 'MODIFY') "
                              "AND related_memory_id IS NOT NULL AND memory_id != related_memory_id"):
            a, b = f"M{d['memory_id']}", f"M{d['related_memory_id']}"
            if a in graph and b in graph:
                label = HISTORY_LABELS.get(d["sub_type"], "replaced")
                graph.add_edge(a, b, label=label, style="dashed")
    for link_id, (how, by) in _ended_links(conn).items():
        node = f"M{link_id}"
        if node in graph and graph.nodes[node]["status"] != "active":
            graph.nodes[node]["ended"] = how
            graph.nodes[node]["ended_by"] = by
    _add_dependencies(conn, graph, report, rows, show_dependencies)
    return graph


def _add_dependencies(conn, graph: nx.DiGraph, report=None, rows=None, show_arrows: bool = True) -> None:
    """DEPENDS_ON edges and revalidation marks, from one report of the existing dependency module."""
    report = dependency_impact.find_impacts(conn) if report is None else report
    if rows is None:
        rows = conn.execute(db.MEMORY_SELECT + " ORDER BY m.id").fetchall()
    current = {}                                       # (entity id, attribute) -> active memories, by id
    for r in rows:
        if r["status"] == "active":
            current.setdefault((r["entity_id"], r["attribute"]), []).append(r)
    for item in report.ignored:                        # self-dependency or unknown upstream: shown, never linked
        node = f"M{item.memory_id}"
        if node in graph:
            graph.nodes[node]["note"] = ("ignored: depends on itself" if "itself" in item.reason
                                         else "upstream not in memory")
            graph.nodes[node]["note_reason"] = item.reason
    for edge in report.edges if show_arrows else ():
        source = f"M{edge.memory_id}"
        if source not in graph:                  # filtered out (another entity, or past values hidden)
            continue
        label = f"depends on · {attribute_label(edge.watched)}"
        # Same environment rule as impact detection: equal scopes, or either one is 'general'
        upstream_values = [f"M{r['id']}" for r in current.get((edge.upstream_id, edge.watched), ())
                           if f"M{r['id']}" in graph and _compatible(r["scope"], edge.scope)]
        if upstream_values:                      # the value it relies on right now
            for target in upstream_values:
                graph.add_edge(source, target, label=label, kind="depends_on", dependency_id=edge.memory_id,
                               upstream=edge.upstream)
        else:                                    # no current value shown: point at the upstream entity
            target = f"E{edge.upstream_id}"
            if target not in graph:
                graph.add_node(target, label=edge.upstream, kind="entity")
            graph.add_edge(source, target, label=label, kind="depends_on", dependency_id=edge.memory_id,
                           upstream=edge.upstream)
    for memory_id, reasons in report.reasons().items():
        node = f"M{memory_id}"
        if node in graph:
            graph.nodes[node]["revalidate"] = True
            graph.nodes[node]["revalidation"] = reasons


def edge_kind(data: dict) -> str:
    """'depends_on', 'history' or 'attribute'."""
    if data.get("kind") == "depends_on":
        return "depends_on"
    return "history" if data.get("style") == "dashed" else "attribute"


def _name(graph, node) -> str:
    data = graph.nodes[node]
    if data.get("kind") == "entity":
        return data["label"]
    return data["label"].split("\n")[0]


def connections(graph: nx.DiGraph, node: str) -> list:
    """Why `node` is connected: one (direction, kind, other node, sentence) per arrow, outgoing first, then
    incoming, each in the graph's order. Reads only the graph."""
    found = []
    name = _name(graph, node)
    for _, other, data in graph.out_edges(node, data=True):
        kind, label, them = edge_kind(data), data.get("label", ""), _name(graph, other)
        if kind == "depends_on":
            text = (f"{name} is a dependency link: it relies on {them}"
                    f" ({label.replace('depends on · ', '')}) of {data.get('upstream')}.")
        elif kind == "history":
            text = f"{name} {label} {them}: it took over from that value."
        else:
            text = f"{them} is what is known about {name} ({label})."
        found.append(("out", kind, other, text))
    for other, _, data in graph.in_edges(node, data=True):
        kind, label, them = edge_kind(data), data.get("label", ""), _name(graph, other)
        if kind == "depends_on":
            text = f"{them} relies on {name} ({label.replace('depends on · ', '')})."
        elif kind == "history":
            text = f"{them} {label} {name}: {name} is the earlier value."
        else:
            text = f"{name} is a fact about {them} ({label})."
        found.append(("in", kind, other, text))
    return found


def summary(graph: nx.DiGraph) -> dict:
    """Counts of what is drawn: subjects, memories, arrows by kind, and separate groups (weakly connected)."""
    kinds = {"attribute": 0, "history": 0, "depends_on": 0}
    for _, _, data in graph.edges(data=True):
        kinds[edge_kind(data)] += 1
    return {"subjects": sum(1 for _, d in graph.nodes(data=True) if d.get("kind") == "entity"),
            "memories": sum(1 for _, d in graph.nodes(data=True) if d.get("kind") == "memory"),
            "marked": sum(1 for _, d in graph.nodes(data=True) if d.get("revalidate")),
            "groups": nx.number_weakly_connected_components(graph) if graph.number_of_nodes() else 0, **kinds}


def to_dot(graph: nx.DiGraph) -> str:
    """Convert the graph to Graphviz DOT text (st.graphviz_chart draws it in the browser)."""
    def esc(text):
        return str(text).replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")

    lines = ["digraph G {", "  rankdir=LR;", '  node [fontname="Helvetica", fontsize=10];',
             '  edge [fontname="Helvetica", fontsize=9, color="#777777"];']
    for node, data in graph.nodes(data=True):
        if data.get("kind") == "entity":
            lines.append(f'  "{node}" [label="{esc(data["label"])}", shape=box, style="rounded,filled", '
                         f'fillcolor="#e3f2fd", color="#1565c0"];')
        else:
            colour = STATUS_COLOURS.get(data.get("status"), "#555555")
            lines.append(f'  "{node}" [label="{esc(data["label"])}", shape=ellipse, color="{colour}", '
                         f'fontcolor="{colour}"];')
    for a, b, data in graph.edges(data=True):
        style = f', style={data["style"]}' if data.get("style") else ""
        lines.append(f'  "{a}" -> "{b}" [label="{esc(data.get("label", ""))}"{style}];')
    lines.append("}")
    return "\n".join(lines)
