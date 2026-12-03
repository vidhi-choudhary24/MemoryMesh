"""Connections: what MemoryMesh knows about each subject, and which value replaced, corrected or
ended which. Drawn in the colours of the active Light / Dark mode."""
import streamlit as st

from memorymesh import db
from memorymesh.graph import build_graph
from ui import components as ui
from ui import state
from ui.graph_view import to_dot

conn = state.conn()
ui.page_header("Remember", "Connections",
               "Each subject sits on the left, with what is known about it. Follow an arrow labelled "
               "*replaced*, *corrected* or *ended* to see which value took over from which.")

c1, c2, _ = st.columns([1, 1, 1], vertical_alignment="bottom")
entity = c1.selectbox("Entity", ["All"] + db.entity_names(conn))
include = c2.toggle("Include past values", value=True,
                    help="Show historical, corrected and rejected memories as well as current ones.")
graph = build_graph(conn, include_inactive=include, entity=None if entity == "All" else entity)
if graph.number_of_nodes() == 0:
    ui.empty_state("Memory is empty", "Add something to remember first; the connections are drawn from what "
                   "is stored.", icon="hub")
else:
    st.graphviz_chart(to_dot(graph, ui.theme_type()))
    st.caption(f"{graph.number_of_nodes()} nodes · {graph.number_of_edges()} connections")
    st.markdown(f"**How to read it.** Rounded boxes are memories; the outline shows their status: "
                f"{ui.status_pill('active')} {ui.status_pill('pending_review')} {ui.status_pill('historical')} "
                f"{ui.status_pill('rejected')}. Past values have a dashed outline. Solid arrows name what is known "
                "about a subject; dashed arrows run from a newer value to the one it *replaced*, *corrected* "
                "or *ended*.")
