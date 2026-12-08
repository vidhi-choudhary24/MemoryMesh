"""See what will change: the detailed impact preview. Runs the real memory engine on a disposable copy
of the database and shows every consequence, field by field, before you decide."""
import streamlit as st

from ui import components as ui
from ui import impact

ui.page_header("Understand", "See what *will change*",
               "The careful view. Try a piece of information against your memory and see the decision, the "
               "reason, and every historical field it would touch. Nothing is saved unless you confirm.", art="conflict-resolution")

form, how = st.columns([3, 1], gap="large")
with form:
    impact.input_form("impact")
with how:
    st.caption("HOW THE PREVIEW WORKS")
    st.markdown("1. Your database is copied into a temporary, in-memory database.\n"
                "2. MemoryMesh's real engine reads the text on that copy: same extraction, same checks, "
                "same decision rules.\n"
                "3. The copy is compared with your memory, then thrown away. Your memory is only read.\n"
                "4. **Confirm and save** processes the same text for real, and only if memory has not "
                "changed since the preview.")

impact.preview_panel("impact", detailed=True)
