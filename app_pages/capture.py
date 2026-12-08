"""Add something to remember: a writing-first page. Every note is previewed first; nothing is saved
until you confirm. "Link two subjects" records a dependency the same way: checked, previewed, confirmed."""
import streamlit as st

from ui import components as ui
from ui import impact
from ui import state

ui.page_header("Remember", "Add something *to remember*",
               "Write it the way you would tell a colleague: one or two plain sentences. Before keeping "
               "anything, MemoryMesh shows you what it would change, and why.",
               art="dependency-graph" if state.using_dependency_workspace() else "conflict-resolution")

MODES = {"note": "Write a note", "link": "Link two subjects"}
st.session_state.setdefault("capture_mode", "note")
if st.session_state.pop(impact.OPEN_LINK_KEY, False):        # opened from Connections
    st.session_state["capture_mode"] = "link"
mode = st.segmented_control("What do you want to add?", list(MODES), required=True, key="capture_mode",
                            format_func=impact.marked("capture_mode", MODES.get, "note"))

if mode == "link":
    write, notes = st.columns([3, 1], gap="large")
    with write:
        impact.link_form("link")
    with notes:
        st.caption("HOW A LINK WORKS")
        st.markdown(":gray[*Inventory Application depends on The Test Database Server's Python version "
                    "(production).*]")
        st.caption("When the upstream value changes, the dependent subject's other facts are marked for "
                   "revalidation. Nothing is rewritten automatically, and the link itself is never marked.")
    impact.preview_panel("link")
else:
    write, notes = st.columns([3, 1], gap="large")
    with write:
        impact.input_form("capture")
    with notes:
        st.caption("FOR EXAMPLE")
        st.markdown(":gray[*Server A uses Python 3.12 in production.*]\n\n"
                    ":gray[*Correction: the migration happened on 2026-05-25.*]\n\n"
                    ":gray[*I think Server B runs Python 3.11.*]")
        st.caption("Dates in the text say when something became true. Without one, the day you received it "
                   "is used, and marked as an estimate.")

    impact.preview_panel("capture")
