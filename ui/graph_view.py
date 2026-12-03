"""Draw the memory graph (built by memorymesh.graph.build_graph) as Graphviz DOT in the app's style.

Graphviz renders outside Streamlit's theme, so colours come from ui.theme.GRAPH_PALETTES for the
mode the reader chose. The background is transparent, and every label sits either on the page
background in a colour chosen for that mode, or inside a filled shape with its own contrast.
"""
import networkx as nx

from .theme import GRAPH_PALETTES, STATUS_LABELS


def _esc(text) -> str:
    return str(text).replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")


def to_dot(graph: nx.DiGraph, mode: str = "light") -> str:
    p = GRAPH_PALETTES.get(mode, GRAPH_PALETTES["light"])
    lines = ["digraph G {", '  rankdir=LR; bgcolor="transparent"; nodesep=0.35; ranksep=0.9; pad=0.2;',
             f'  node [fontname="Helvetica", fontsize=11, fontcolor="{p["text"]}", penwidth=1.4];',
             f'  edge [fontname="Helvetica", fontsize=10, color="{p["edge"]}", fontcolor="{p["muted"]}", '
             'arrowsize=0.7, penwidth=1.1];']
    for node, data in graph.nodes(data=True):
        if data.get("kind") == "entity":
            lines.append(f'  "{node}" [label="{_esc(data["label"])}", shape=box, style="rounded,filled", '
                         f'fillcolor="{p["entity_fill"]}", color="{p["entity_line"]}", fontsize=13, '
                         'margin="0.25,0.12"];')
        else:
            status = data.get("status")
            colour = p["status"].get(status, p["muted"])
            # build_graph puts "[status]" on the last line of the label; show the readable status instead
            label = data["label"].rsplit("\n[", 1)[0] + f"\n{STATUS_LABELS.get(status, status)}"
            style = "rounded,filled" if status in ("active", "pending_review") else "rounded,filled,dashed"
            lines.append(f'  "{node}" [label="{_esc(label)}", shape=box, style="{style}", '
                         f'fillcolor="{p["memory_fill"]}", color="{colour}", margin="0.18,0.08"];')
    for a, b, data in graph.edges(data=True):
        style = f', style={data["style"]}, color="{p["muted"]}"' if data.get("style") else ""
        lines.append(f'  "{a}" -> "{b}" [label="  {_esc(data.get("label", ""))}  "{style}];')
    lines.append("}")
    return "\n".join(lines)
