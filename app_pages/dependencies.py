"""Manage dependencies (Stage 4E): every dependency link of this workspace, with its state, and Edit and Remove.
Dependency intelligence workspace only.

The list comes from dependency_manage.inventory(): one find_impacts() of this workspace's database (the same
detection the graph, the overview and Impact & revalidation use). A link's state is worked out every time; it is
never stored. Editing and removing are the only writes this page can make, each previewed first and saved through
ui/manage_links.py and memorymesh/dependency_manage.py inside state.write_connection(). Nothing is ever deleted:
a removed or edited link is kept as history, and dependent memories are never rewritten.
"""
import streamlit as st

from memorymesh import dependency_manage as dm
from ui import components as ui
from ui import manage_links
from ui import state


def plural(n: int, word: str, many: str = "") -> str:
    return f"{n} {word if n == 1 else (many or word + 's')}"


def links() -> None:
    ui.section("Go to")
    st.page_link("app_pages/capture.py", label="Add or link subjects", icon=":material/add_link:")
    st.page_link("app_pages/revalidation.py", label="Impact & revalidation", icon=":material/published_with_changes:")
    st.page_link("app_pages/graph.py", label="Dependency graph", icon=":material/hub:")
    st.page_link("app_pages/dependency_overview.py", label="Dependency overview", icon=":material/account_tree:")


manage_links.wait_for_save()        # a save still running in a run a further click stopped
conn = state.conn()
inv = dm.inventory(conn)
counts = inv.counts()

if not inv.links:
    lede = "There are no current dependency links in this workspace."
elif counts["broken"] or counts["warnings"]:
    lede = (f"**{plural(counts['links'], 'link')}**; {plural(counts['broken'] + counts['warnings'], 'link needs', 'links need')}"
            " attention. Edit or remove a link here: each change is previewed first, and nothing is deleted.")
else:
    lede = (f"**{plural(counts['links'], 'link')}**, all followed. Edit or remove a link here: each change is "
            "previewed first, and nothing is deleted.")
ui.page_header("Dependency intelligence", "Manage *dependencies*", lede, art="dependency-graph")
manage_links.outcome_banner()       # the result of the last edit or removal, if any
manage_links.notice()

if not inv.links:
    if inv.past:
        ui.empty_state("No current links", "Every link recorded here has been removed or replaced; they are listed "
                       "below as history. Link two subjects on the Add page to record a new one.", icon="link_off")
    else:
        ui.empty_state("No dependency links yet", "Record that one subject depends on another on the Add page, or "
                       "load the guided example on the Dependency overview.", icon="add_link")
    if inv.pending:
        st.caption(f":material/rate_review: {plural(inv.pending, 'dependency claim')} "
                   f"{'waits' if inv.pending == 1 else 'wait'} in Things to review.")
    manage_links.past_section(inv.past)
    links()
    st.stop()

with st.container(horizontal=True, gap="large"):
    ui.stat_tile("Current links", counts["links"], "Dependency links that are current in this workspace.")
    ui.stat_tile("Followed", counts["followed"], "Links impact detection follows. The others name no known subject, "
                                                 "or the subject itself.")
    ui.stat_tile("Need attention", counts["broken"] + counts["warnings"],
                 "Links with a problem: not followed, recorded twice, a loop, or nothing to watch or mark.")
    ui.stat_tile("Carry a change", counts["carrying"], "Links through which an upstream change flags memories now.")

st.divider()
main, aside = st.columns([5, 3], gap="large")
with main:
    ui.section("Links", "One card per current link, in order of the subject that depends on another.")
    choice = st.segmented_control("Show", manage_links.FILTERS, default=manage_links.SHOW_ALL,
                                  key=manage_links.FILTER_KEY, label_visibility="collapsed") or manage_links.SHOW_ALL
    shown = manage_links.selected(inv.links, choice)
    if not shown:
        st.markdown("No link matches this filter.")
    for link in shown:
        manage_links.card(conn, link)
    manage_links.past_section(inv.past)

with aside:
    ui.section("How this works")
    st.markdown("- **Edit** points a link at another subject, or changes its type or environment. The new link is "
                "recorded and the old one is kept as history.\n"
                "- **Remove** ends a link. It is kept as history with your reason; no subject or fact is deleted.\n"
                "- Before anything is saved, the preview shows every memory whose revalidation state would change. "
                "Dependent memories are never rewritten.\n"
                "- Only the four supported types can be recorded: Python version, Node.js version, database host and "
                "operating system.")
    if inv.pending:
        st.caption(f":material/rate_review: {plural(inv.pending, 'dependency claim')} "
                   f"{'waits' if inv.pending == 1 else 'wait'} in Things to review.")
    links()
