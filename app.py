"""MemoryMesh: Streamlit entry point.

Run from the project folder:
    streamlit run app.py

This file sets up the page, the shared sidebar (which database is shown, the demo and reset
controls) and the navigation. Each page lives in app_pages/; shared presentation code in ui/.
"""
import sqlite3

import streamlit as st

from memorymesh import __version__, config, db, demo, llm
from ui import state
from ui.theme import POSITIONING, TAGLINE

st.set_page_config(page_title="MemoryMesh", page_icon=":material/hub:", layout="wide")

# Each confirmation is one-time permission for one database. The actions run in button callbacks
# (before the next script run), where Streamlit allows the confirmation box to be unticked again.
RESET_CONFIRM_KEYS = {state.MY_MEMORY: "confirm_reset_my_memory", state.DEMO_SANDBOX: "confirm_reset_demo_sandbox"}
DEMO_CONFIRM_KEY = "confirm_demo_replay"
SIDEBAR_MESSAGE_KEY = "sidebar_message"


def _reset_store(conn, store_name: str, confirm_key: str) -> None:
    try:
        db.reset(conn)
        st.session_state[SIDEBAR_MESSAGE_KEY] = ("success", f"Memory cleared in {store_name.lower()}.")
    except sqlite3.Error as exc:            # e.g. the database is locked: nothing was deleted
        st.session_state[SIDEBAR_MESSAGE_KEY] = ("error", f"Memory was NOT cleared in {store_name.lower()}: {exc}")
    finally:
        st.session_state[confirm_key] = False      # every attempt needs a fresh confirmation


def _replay_demo(conn) -> None:
    try:
        events = demo.replay(conn)
        st.session_state[SIDEBAR_MESSAGE_KEY] = ("success",
                                                 f"Demo loaded into the sandbox: {len(events)} events replayed.")
    except (sqlite3.Error, demo.UnsafeDemoTarget) as exc:     # the replay guard refused, or the database failed
        st.session_state[SIDEBAR_MESSAGE_KEY] = ("error", f"The demo was NOT loaded: {exc}")
    finally:
        st.session_state[DEMO_CONFIRM_KEY] = False


def page(path: str, title: str, icon: str, help: str):
    return st.Page(path, title=title, icon=f":material/{icon}:", help=help)


navigation = st.navigation({
    "": [
        page("app_pages/overview.py", "Home", "home",
             "Your memory at a glance: what changed recently and what is waiting for you."),
    ],
    "Remember": [
        page("app_pages/capture.py", "Add something to remember", "edit_note",
             "Write it down. MemoryMesh shows what it would change before anything is saved."),
        page("app_pages/library.py", "Your archive", "local_library",
             "Every memory, current and past, with where it came from (formerly the Memory library)."),
        page("app_pages/timeline.py", "How things changed", "timeline",
             "One subject's history: each value, when it was true, and why it changed."),
        page("app_pages/graph.py", "Connections", "hub",
             "What MemoryMesh knows about each subject, and which value replaced which."),
    ],
    "Understand": [
        page("app_pages/intelligence.py", "Things to review", "rate_review",
             "Conflicts MemoryMesh will not guess about (the Intelligence centre)."),
        page("app_pages/impact.py", "See what will change", "compare_arrows",
             "The detailed impact preview: every consequence, field by field, before saving."),
        page("app_pages/ask.py", "Ask about what you remember", "forum",
             "Plain-English questions, answered only from memory, with the evidence."),
    ],
    "Settings": [
        page("app_pages/settings.py", "Settings & privacy", "shield_lock",
             "Where your data lives, what leaves this computer, and how it looks."),
    ],
})

# ---------------- Shared sidebar ----------------
with st.sidebar:
    st.markdown("## MemoryMesh")
    st.caption(f"*{TAGLINE}*  \n{POSITIONING} · v{__version__}")
    # persist_state="session": the chosen database must survive page switches. Without it Streamlit
    # resets the widget on every page change and the app would silently switch back to My memory.
    store = st.radio("Showing", list(state.stores()), horizontal=True, key=state.STORE_KEY,
                     persist_state="session",
                     help="The demo runs in its own sandbox database, separate from your memories.")
    conn = state.conn()
    if state.using_demo():
        st.info("You are looking at the **demo sandbox**, not your own memories.", icon=":material/science:")
    if llm.is_configured():
        st.caption(f":material/check_circle: AI extraction available · {config.GEMINI_MODEL}")
    else:
        st.caption(":material/rule: No API key: facts are read by the rule-based extractor.")
    st.caption(":material/contrast: **Light or dark?** Open the menu **⋮** at the top right and choose "
               "*Light*, *Dark* or *System*.")

    with st.expander("Data controls", icon=":material/tune:"):
        if not state.using_demo():
            st.caption("The demo runs in a separate **Demo sandbox** database. Switch to it above to load "
                       "the demo; your own memories are never touched.")
        else:
            confirm_demo = st.checkbox("I want to wipe the demo sandbox and replay the demo", key=DEMO_CONFIRM_KEY)
            st.button("Load demo scenario", icon=":material/play_arrow:", width="stretch",
                      disabled=not confirm_demo,
                      help="Wipes the demo sandbox only and replays the 13 scripted demo events (no AI needed).",
                      on_click=_replay_demo, args=(conn,))
        reset_key = RESET_CONFIRM_KEYS[store]
        confirm = st.checkbox(f"I want to delete all memories in {store.lower()}", key=reset_key)
        st.button("Reset memory", icon=":material/delete_forever:", width="stretch", disabled=not confirm,
                  on_click=_reset_store, args=(conn, store, reset_key))
    message = st.session_state.pop(SIDEBAR_MESSAGE_KEY, None)
    if message:
        (st.success if message[0] == "success" else st.error)(message[1])

navigation.run()
