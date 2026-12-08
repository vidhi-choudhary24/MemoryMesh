"""Settings & privacy: where data lives, how notes are read, what leaves the computer, and how the app
looks. Read-only: settings are changed in the .env file (see README). The API key is never shown."""
import streamlit as st

from memorymesh import __version__, config, llm
from ui import components as ui
from ui import state

conn = state.conn()
ui.page_header("Settings", "Settings *& privacy*",
               "MemoryMesh is local-first. Your memories live in a file on this computer, and you can see "
               "exactly when anything is sent elsewhere.")

path = state.all_stores()[state.current_store()]
tables = ["memories", "entities", "sources", "observations", "decisions", "evidence", "memory_history"]
counts = {t: conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for t in tables}
configured = llm.is_configured()

left, right = st.columns([3, 2], gap="large")
with left:
    ui.section("What leaves this computer")
    st.markdown("- **Nothing**, when no API key is set or the mode is `rules`.\n"
                "- With an API key, in `auto` or `llm` mode: the **text you add** is sent to Google Gemini to "
                "extract facts. Replies are cached in the database, so an identical request is not sent twice.\n"
                "- If you tick *Add an AI-written introduction* when asking a question: **only the question** "
                "is sent, never your stored memories.")
    st.space("small")
    ui.section("How your notes are read")
    st.markdown(f"Gemini API key: {':green-badge[configured]' if configured else ':gray-badge[not set]'}  ·  "
                f"model `{config.GEMINI_MODEL}`  ·  mode `{config.EXTRACTION_MODE}`")
    st.caption("auto = AI with automatic fallback to rules · llm = AI only · rules = no AI. Whatever reads "
               "the note, the decision about memory is always made by MemoryMesh's own rules, never by the AI.")
    st.space("small")
    ui.section("Appearance")
    st.markdown("Open the menu **⋮** at the top right and choose **Light**, **Dark** or **System** (follow "
                "this computer). Both modes use the same palette family, and every page, chart and table "
                "follows the choice.")
    st.caption("The choice stays while you move between pages. Streamlit stores it per page address, so "
               "reloading on another page, or opening its address directly, can return to *System*.")
    st.caption(f"This page is currently shown in **{ui.theme_type()}** mode.")

with right:
    ui.section("Where your memories live")
    st.markdown(f"Showing **{state.current_store()}**: the file `{path.name}` in the project's "
                f"`{path.parent.name}` folder.")
    st.caption("Your memories, the demo sandbox and the dependency workspace are three separate files. Demo "
               "replays refuse to run against your memory.")
    st.dataframe({"Table": list(counts), "Rows": list(counts.values())}, hide_index=True,
                 alt="Number of rows in each table of the selected database")

st.divider()
st.caption(f"MemoryMesh v{__version__} · settings are changed in the `.env` file (see README).")
