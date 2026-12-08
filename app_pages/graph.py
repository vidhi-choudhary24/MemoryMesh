"""Connections: what MemoryMesh knows about each subject, and which value replaced, corrected or
ended which. Drawn in the colours of the active Light / Dark mode.

Views (Stage 4F), all read-only and optional; with the default controls the graph is the one it always was:
  * a subject's dependency chain: the subject, what it depends on and what depends on it (any hops);
  * one environment: only memories compatible with it (equal, or 'every environment');
  * which kinds of arrows are drawn (history, dependencies);
  * "Inspect": one memory or subject at a time, with every arrow explained, its revalidation reasons, and why
    a link is ignored, removed or edited.
The view's choices start with state.ACTION_STATE_PREFIX, so a workspace switch forgets them, and their keys name
the store shown, so each store has its own controls: the environment, show and arrows controls have the same
options everywhere, and a browser re-sends a control's last value once when a control with the same identity is
drawn again, even after the server forgot it. Showing the page never writes to the database."""
import streamlit as st

from memorymesh import db
from memorymesh.dependency_form import SCOPES
from memorymesh.graph import CHAIN, SUBJECT, UPSTREAM, build_graph, connections, summary
from memorymesh.normalize import attribute_label, is_dependency_attribute
from ui import components as ui
from ui import impact, navigation, state
from ui.graph_view import to_dot

PREFIX = state.ACTION_STATE_PREFIX + "graph:"
ALL_SCOPES = "All environments"
FOCUS = {SUBJECT: "Only this subject", CHAIN: "With its dependency chain"}
HISTORY, DEPENDENCIES = "History", "Dependencies"
LARGE = 150                      # memories drawn before the page suggests a narrower view


def view_key(name: str, store: str) -> str:
    """The session key of one of the view's controls for one store (My memory, Demo sandbox, Dependency workspace)."""
    return f"{PREFIX}{store}:{name}"


def plural(n: int, word: str, many: str = "") -> str:
    return f"{n} {word if n == 1 else (many or word + 's')}"


def hops(items) -> str:
    return ", ".join(f"{ui.plain(name)} ({h} hop{'s' if h != 1 else ''})" for h, name in items) or "none"


conn = state.conn()
SCOPE_KEY, FOCUS_KEY, ARROWS_KEY, INSPECT_KEY = (view_key(n, state.current_store())
                                                 for n in ("scope", "focus", "arrows", "inspect"))
ui.page_header("Remember", "Connections",
               "Each subject sits on the left, with what is known about it. Follow an arrow labelled "
               "*replaced*, *corrected* or *ended* to see which value took over from which, and an arrow "
               "labelled *depends on* to see what a subject relies on.", art="dependency-graph")

with st.container(horizontal=True, vertical_alignment="center"):
    st.caption("To record that one subject depends on another, link them on the Add page.")
    if st.button("Link two subjects", icon=":material/add_link:", key="graph_open_link"):
        st.session_state[impact.OPEN_LINK_KEY] = True
        st.switch_page("app_pages/capture.py")

c1, c2, c3 = st.columns([1, 1, 1], vertical_alignment="bottom")
entity = c1.selectbox("Entity", ["All"] + db.entity_names(conn))
include = c2.toggle("Include past values", value=True,
                    help="Show historical, corrected and rejected memories as well as current ones.")
ENVIRONMENTS = [ALL_SCOPES] + [s for s in SCOPES if s != "general"]
if st.session_state.get(SCOPE_KEY) not in ENVIRONMENTS:
    st.session_state.pop(SCOPE_KEY, None)
scope = c3.selectbox("Environment", ENVIRONMENTS, key=SCOPE_KEY,
                     help="Only memories that hold in this environment: its own, and those for every environment.")
scope = None if scope == ALL_SCOPES else scope
c4, c5 = st.columns([1, 2], vertical_alignment="bottom")
focus = SUBJECT
if entity != "All":
    focus = c4.segmented_control("Show", list(FOCUS), format_func=FOCUS.get, default=SUBJECT, key=FOCUS_KEY,
                                 help="With its dependency chain adds every subject it depends on and every "
                                      "subject that depends on it, through current dependency links.") or SUBJECT
arrows = c5.pills("Arrows", [HISTORY, DEPENDENCIES], selection_mode="multi", default=[HISTORY, DEPENDENCIES],
                  key=ARROWS_KEY, help="Hide a kind of arrow to make a large graph easier to read. Revalidation "
                                       "marks stay.")

graph = build_graph(conn, include_inactive=include, entity=None if entity == "All" else entity, focus=focus,
                    scope=scope, show_history=HISTORY in arrows, show_dependencies=DEPENDENCIES in arrows)
if graph.number_of_nodes() == 0:
    if scope is not None or (entity != "All" and not include):
        ui.empty_state("Nothing to draw in this view", "No memory matches these choices. Choose *All "
                       "environments* or turn *Include past values* on.", icon="filter_alt_off")
    else:
        ui.empty_state("Memory is empty", "Add something to remember first; the connections are drawn from what "
                       "is stored.", icon="hub")
    st.stop()

counts = summary(graph)
if focus == CHAIN:
    chain = graph.graph.get("chain", {})
    shown = [(d, h, graph.nodes[f"E{i}"]["label"]) for i, (d, h) in chain.items() if f"E{i}" in graph]
    ups = sorted((h, name) for d, h, name in shown if d == UPSTREAM)
    downs = sorted((h, name) for d, h, name in shown if d != UPSTREAM)
    st.caption(f"**{ui.plain(entity)}** depends on: {hops(ups)}. Depends on {ui.plain(entity)}: {hops(downs)}. "
               "Only current dependency links are followed.")
if counts["memories"] > LARGE:
    st.info(f"{counts['memories']} memories are drawn. Choose a subject (with its dependency chain), an "
            "environment, or hide a kind of arrow to make the graph easier to read.", icon=":material/zoom_in:")
# The node chosen under Inspect (below) is emphasised in the drawing; the choice itself is not changed here
inspected = st.session_state.get(INSPECT_KEY)
st.graphviz_chart(to_dot(graph, ui.theme_type(), inspected if inspected in graph else None))
st.caption(f"{graph.number_of_nodes()} nodes · {graph.number_of_edges()} connections")
st.caption(f"{plural(counts['subjects'], 'subject')} · {plural(counts['memories'], 'memory', 'memories')} · "
           f"{plural(counts['history'], 'history arrow')} · {plural(counts['depends_on'], 'dependency arrow')} · "
           f"{counts['marked']} marked for revalidation · {plural(counts['groups'], 'separate group')}")
st.markdown(f"**How to read it.** Rounded boxes are memories; the outline shows their status: "
            f"{ui.status_pill('active')} {ui.status_pill('pending_review')} {ui.status_pill('historical')} "
            f"{ui.status_pill('rejected')}. Past values have a dashed outline. Solid arrows name what is known "
            "about a subject; dashed arrows run from a newer value to the one it *replaced*, *corrected* "
            "or *ended*. Bold blue arrows labelled *depends on* run from a dependency to the upstream "
            "value (or subject) it relies on. A thick orange outline and *Needs revalidation* mark a memory "
            "whose upstream changed after it was last confirmed; its evidence gives the reason. The memory or "
            "subject chosen under *Inspect* is drawn with a double outline, and its arrows are highlighted. "
            "Nothing is changed automatically.")

# ---------------- inspect one node ----------------
ui.section("Inspect", "Choose a memory or subject to see every arrow it has in this view, and why.")
nodes = sorted(graph.nodes, key=lambda n: (n[0] != "E", int(n[1:])))
if st.session_state.get(INSPECT_KEY) not in nodes:
    st.session_state.pop(INSPECT_KEY, None)
chosen = st.selectbox("Inspect", nodes, index=None, key=INSPECT_KEY, placeholder="Choose a memory or subject",
                      label_visibility="collapsed",
                      format_func=lambda n: graph.nodes[n]["label"].split("\n")[0]
                      + (" (subject)" if graph.nodes[n].get("kind") == "entity" else ""))
if chosen is not None:
    data = graph.nodes[chosen]
    row = None if data.get("kind") == "entity" else db.get_memory(conn, int(chosen[1:]))
    if data.get("kind") != "entity" and row is None:     # removed since the graph was drawn (a reset elsewhere)
        st.info("This memory is no longer stored. Reload the page to redraw the graph.", icon=":material/refresh:")
        st.stop()
    with st.container(border=True, key=PREFIX + "details"):
        if row is None:
            st.markdown(f"**{ui.plain(data['label'])}** · subject")
        else:
            where = "every environment" if row["scope"] == "general" else row["scope"]
            st.markdown(f"**{ui.plain(row['entity_name'])}** · {attribute_label(row['attribute'])} = "
                        f"**{ui.plain(row['value'])}** · {chosen} · {ui.status_pill(row['status'])} · "
                        f"{ui.plain(where)} · valid {ui.valid_period(row)}")
            if data.get("note_reason"):
                st.warning(ui.plain(data["note_reason"]), title="This link is not followed",
                           icon=":material/link_off:")
            if data.get("ended") == "removed":
                st.caption(":material/link_off: A person removed this dependency link. It is kept as history.")
            elif data.get("ended") == "edited":
                st.caption(f":material/edit: A person edited this dependency link: M{data['ended_by']} replaced "
                           "it. It is kept as history.")
            for reason in data.get("revalidation", ()):
                st.warning(ui.plain(reason), title="Needs revalidation", icon=":material/published_with_changes:")
        lines = connections(graph, chosen)
        st.markdown("\n".join(f"- {ui.plain(text)}" for _, _, _, text in lines) if lines
                    else "No arrow in this view.")
        if row is not None:
            targets = []
            if is_dependency_attribute(row["attribute"]) and navigation.available("app_pages/dependencies.py"):
                targets.append(("app_pages/dependencies.py", "Manage dependencies", "cable"))
            if data.get("revalidate") and navigation.available("app_pages/revalidation.py"):
                targets.append(("app_pages/revalidation.py", "Impact & revalidation", "published_with_changes"))
            if navigation.available("app_pages/timeline.py"):
                targets.append(("app_pages/timeline.py", "How things changed", "timeline"))
            for path, label, icon in targets:
                st.page_link(path, label=label, icon=f":material/{icon}:")
