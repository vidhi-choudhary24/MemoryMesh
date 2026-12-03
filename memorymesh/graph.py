"""Build the memory graph with NetworkX and draw it with Streamlit's built-in Graphviz chart.

Nodes: entities (boxes) and memories (ellipses, coloured by status).
Edges: entity -> memory (labelled with the attribute) and new memory -> old memory
       (labelled 'replaced' or 'corrected') so you can follow how a fact changed.
"""
import networkx as nx

from . import db
from .normalize import attribute_label

STATUS_COLOURS = {
    "active": "#2e7d32",
    "historical": "#9e9e9e",
    "corrected": "#9e9e9e",
    "pending_review": "#ef6c00",
    "rejected": "#c62828",
}


def build_graph(conn, include_inactive: bool = True, entity: str = None) -> nx.DiGraph:
    graph = nx.DiGraph()
    statuses = None if include_inactive else ("active", "pending_review")
    rows = conn.execute(db.MEMORY_SELECT + " ORDER BY m.id").fetchall()
    for r in rows:
        if statuses and r["status"] not in statuses:
            continue
        if entity and r["entity_name"] != entity:
            continue
        e_node = f"E{r['entity_id']}"
        graph.add_node(e_node, label=r["entity_name"], kind="entity")
        scope = "" if r["scope"] == "general" else f"\n{r['scope']}"
        value = r["value"] if len(r["value"]) <= 28 else r["value"][:27] + "…"
        graph.add_node(f"M{r['id']}", label=f"M{r['id']}: {value}{scope}\n[{r['status']}]",
                       kind="memory", status=r["status"])
        graph.add_edge(e_node, f"M{r['id']}", label=attribute_label(r["attribute"]))
    for d in conn.execute("SELECT * FROM decisions WHERE decision IN ('REPLACE', 'MODIFY') "
                          "AND related_memory_id IS NOT NULL AND memory_id != related_memory_id"):
        a, b = f"M{d['memory_id']}", f"M{d['related_memory_id']}"
        if a in graph and b in graph:
            label = {"correction": "corrected", "human_end": "ended"}.get(d["sub_type"], "replaced")
            graph.add_edge(a, b, label=label, style="dashed")
    return graph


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
