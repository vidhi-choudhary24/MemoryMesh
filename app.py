"""MemoryMesh: Streamlit entry point.

Run from the project folder:
    streamlit run app.py

This file sets up the page, the shared sidebar (which workspace and database are shown, the demo and
reset controls) and the navigation. One app, one address, two workspaces:
  * Standard memory (the default): your memory and the demo sandbox.
  * Dependency intelligence: a separate database for dependencies and revalidation.
Each workspace has its own page list (ui/navigation.py). Each page lives in app_pages/; shared
presentation code in ui/.
"""
import sqlite3

import streamlit as st

from memorymesh import __version__, config, db, demo, llm
from ui import navigation as nav
from ui import state
from ui.components import theme_type
from ui.theme import BRAND, POSITIONING, TAGLINE, apply_styles

st.set_page_config(page_title="MemoryMesh", page_icon=str(BRAND["favicon"]), layout="wide")

# Each confirmation is one-time permission for one database. The actions run in button callbacks
# (before the next script run), where Streamlit allows the confirmation box to be unticked again.
RESET_CONFIRM_KEYS = {state.MY_MEMORY: "confirm_reset_my_memory", state.DEMO_SANDBOX: "confirm_reset_demo_sandbox"}
DEMO_CONFIRM_KEY = "confirm_demo_replay"
SIDEBAR_MESSAGE_KEY = "sidebar_message"


def _reset_store(store_name: str, confirm_key: str) -> None:
    try:
        with state.write_connection(store_name) as conn:      # the app's write lock, a dedicated connection
            db.reset(conn)
        st.session_state[SIDEBAR_MESSAGE_KEY] = ("success", f"Memory cleared in {store_name.lower()}.")
    except sqlite3.Error as exc:            # e.g. the database is locked: nothing was deleted
        st.session_state[SIDEBAR_MESSAGE_KEY] = ("error", f"Memory was NOT cleared in {store_name.lower()}: {exc}")
    finally:
        st.session_state[confirm_key] = False      # every attempt needs a fresh confirmation


def _replay_demo() -> None:
    try:
        with state.write_connection(state.DEMO_SANDBOX) as conn:     # the replay guard still checks the file
            events = demo.replay(conn)
        st.session_state[SIDEBAR_MESSAGE_KEY] = ("success",
                                                 f"Demo loaded into the sandbox: {len(events)} events replayed.")
    except (sqlite3.Error, demo.UnsafeDemoTarget) as exc:     # the replay guard refused, or the database failed
        st.session_state[SIDEBAR_MESSAGE_KEY] = ("error", f"The demo was NOT loaded: {exc}")
    finally:
        st.session_state[DEMO_CONFIRM_KEY] = False


# Repair unknown workspace or store values and restore a hidden store choice, before any widget is drawn
state.prepare_session()
workspace = state.current_workspace()
pages = nav.build(workspace)
navigation = st.navigation(pages)
if st.session_state.pop(state.WORKSPACE_SWITCHED_KEY, False):
    # A workspace switch always opens that workspace's home page: no page of the other workspace stays open
    home = next(iter(pages.values()))[0]          # the first page of the first section (ui/navigation.py)
    if navigation.url_path != home.url_path:
        st.switch_page(home)

# ---------------- Shared sidebar ----------------
# The logo sits at the top of the sidebar (and alone at the top left when the sidebar is closed);
# the version matching the reader's Light / Dark mode is used
_mode = theme_type()
apply_styles(_mode)                    # glass surfaces, hover / focus feedback (ui/memorymesh.css)
st.logo(str(BRAND["header"][_mode]), size="large", icon_image=str(BRAND["symbol"][_mode]))
with st.sidebar:
    st.caption(f"**{TAGLINE}**  \n{POSITIONING} · v{__version__}")
    st.radio("Workspace", state.workspaces(), key=state.WORKSPACE_KEY, persist_state="session",
             on_change=state.mark_workspace_switched,
             help="Standard memory: your memory and the demo sandbox. Dependency intelligence: a separate "
                  "database for what depends on what, and what needs revalidating.")
    if state.using_dependency_workspace():
        store = state.DEPENDENCY_WORKSPACE
        st.info("You are in **Dependency intelligence**: its own database, separate from your memory and "
                "the demo sandbox.", icon=":material/account_tree:")
    else:
        # persist_state="session": the chosen database must survive page switches. Without it Streamlit
        # resets the widget on every page change and the app would silently switch back to My memory.
        store = st.radio("Showing", list(state.stores()), horizontal=True, key=state.STORE_KEY,
                         persist_state="session",
                         help="The demo runs in its own sandbox database, separate from your memories.")
        state.remember_store()
    try:
        conn = state.conn()
    except state.WorkspaceConfigError as exc:
        # The configured database paths collide: nothing is opened and no page runs
        st.error(str(exc), icon=":material/error:")
        st.stop()
    if state.using_demo():
        st.info("You are looking at the **demo sandbox**, not your own memories.", icon=":material/science:")
    if llm.is_configured():
        st.caption(f":material/check_circle: AI extraction available · {config.GEMINI_MODEL}")
    else:
        st.caption(":material/rule: No API key: facts are read by the rule-based extractor.")
    st.caption(":material/contrast: **Light or dark?** Open the menu **⋮** at the top right and choose "
               "*Light*, *Dark* or *System*.")

    if not state.using_dependency_workspace():
        # The standard demo and reset controls belong to the Standard workspace only
        with st.expander("Data controls", icon=":material/tune:"):
            if not state.using_demo():
                st.caption("The demo runs in a separate **Demo sandbox** database. Switch to it above to load "
                           "the demo; your own memories are never touched.")
            else:
                confirm_demo = st.checkbox("I want to wipe the demo sandbox and replay the demo",
                                           key=DEMO_CONFIRM_KEY)
                st.button("Load demo scenario", icon=":material/play_arrow:", width="stretch",
                          disabled=not confirm_demo,
                          help="Wipes the demo sandbox only and replays the 13 scripted demo events (no AI needed).",
                          on_click=_replay_demo)
            reset_key = RESET_CONFIRM_KEYS[store]
            confirm = st.checkbox(f"I want to delete all memories in {store.lower()}", key=reset_key)
            st.button("Reset memory", icon=":material/delete_forever:", width="stretch", disabled=not confirm,
                      on_click=_reset_store, args=(store, reset_key))
    message = st.session_state.pop(SIDEBAR_MESSAGE_KEY, None)
    if message:
        (st.success if message[0] == "success" else st.error)(message[1])

navigation.run()
