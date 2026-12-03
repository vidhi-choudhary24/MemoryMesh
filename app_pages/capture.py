"""Add something to remember: a writing-first page. Every note is previewed first; nothing is saved
until you confirm."""
import streamlit as st

from ui import components as ui
from ui import impact

ui.page_header("Remember", "Add something *to remember*",
               "Write it the way you would tell a colleague: one or two plain sentences. Before keeping "
               "anything, MemoryMesh shows you what it would change, and why.")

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
