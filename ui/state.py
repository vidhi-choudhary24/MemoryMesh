"""Which workspace and database the app is showing, and the cached connection to it.

Two workspaces (memorymesh/workspaces.py has the full picture):
  * Standard memory (the default): "My memory" is config.DB_PATH and "Demo sandbox" is
    config.DEMO_DB_PATH, chosen with the sidebar's store selector (STORE_KEY).
  * Dependency intelligence: one database, "Dependency workspace", config.DEPENDENCY_DB_PATH.
The databases are kept strictly apart, and the paths are read on every call (not at import), so tests that
point config at temporary files are always respected. Switching workspace never changes STORE_KEY, so
coming back to Standard memory shows the store that was chosen before.

Connections:
  * Reading: one cached connection per database path (st.cache_resource), shared by every session.
    Pages read through conn(); nothing writes through it.
  * Writing: every write the app makes (saving a previewed note or link, a review decision, resetting a
    store, replaying the demo, loading the dependency scenario) runs inside write_connection(store): it
    holds WRITE_LOCK for the whole operation and uses its own connection, opened for that operation and
    closed afterwards. So two sessions never write at the same time, a session can never commit or roll
    back another session's unfinished transaction, and readers on the shared connection only ever see
    committed data. A check made inside write_connection (a preview's staleness, a review that is still
    waiting) and the write that follows it are one operation: no other write can come in between.
    load_dependency_scenario() also takes WRITE_LOCK, then DEPENDENCY_LOAD_LOCK (always in that order).

Assumption: one server process. WRITE_LOCK coordinates the threads (sessions) of this process only. Another
process writing the same database file is kept out only by SQLite's own write lock, which does not cover
a check made before the write transaction begins (see write_connection).
"""
import threading
from contextlib import contextmanager

import streamlit as st

from memorymesh import config, db, dependency_scenario
from memorymesh import workspaces as ws
from memorymesh.workspaces import WorkspaceConfigError  # noqa: F401  (re-exported for pages and tests)

STORE_KEY = "store"
WORKSPACE_KEY = "workspace"
# A plain (non-widget) copy of the Standard store choice. Streamlit may discard a widget's value while the
# widget is not drawn, and the store selector is not drawn in the Dependency workspace; this copy is never
# discarded, so the choice survives any number of workspace switches.
STANDARD_STORE_MEMO_KEY = "standard_store_choice"
WORKSPACE_SWITCHED_KEY = "workspace_switched"
# Session state of an action in progress on a page (a held confirmation, its form, its last result) uses keys
# starting with this prefix. It belongs to one workspace's database, so a workspace switch clears all of it.
ACTION_STATE_PREFIX = "action:"
STANDARD, DEPENDENCY = ws.STANDARD, ws.DEPENDENCY
MY_MEMORY, DEMO_SANDBOX, DEPENDENCY_WORKSPACE = ws.MY_MEMORY, ws.DEMO_SANDBOX, ws.DEPENDENCY_WORKSPACE

# One lock for the whole app (every session): held for a complete scenario load into the dependency
# workspace, so two loads never overlap in this process. Other processes are kept out by SQLite's own
# write lock, which dependency_scenario.load takes for the whole copy.
DEPENDENCY_LOAD_LOCK = threading.Lock()

# One lock for the whole app (every session): held for each complete write operation (write_connection).
# Re-entrant, so a write operation may call another helper that takes it. Never held while waiting for the AI:
# the writes below run rules extraction, saved demo claims, or (saving a preview) the AI reply the preview
# already obtained, which preview.commit() puts in the cache before extracting again.
WRITE_LOCK = threading.RLock()


def stores() -> dict:
    """The Standard workspace's two databases, as before: {store: path}."""
    return {MY_MEMORY: config.DB_PATH, DEMO_SANDBOX: config.DEMO_DB_PATH}


def all_stores() -> dict:
    """All three databases, by store name."""
    return ws.store_paths()


def workspaces() -> list:
    return list(ws.WORKSPACES)


def current_workspace() -> str:
    workspace = st.session_state.get(WORKSPACE_KEY, ws.DEFAULT_WORKSPACE)
    return workspace if workspace in ws.WORKSPACES else ws.DEFAULT_WORKSPACE


def set_workspace(workspace: str) -> None:
    """Switch workspace. The Standard store choice (STORE_KEY) is left exactly as it was."""
    if workspace not in ws.WORKSPACES:
        raise ValueError(f"Unknown workspace: {workspace!r}")
    st.session_state[WORKSPACE_KEY] = workspace


def using_dependency_workspace() -> bool:
    return current_workspace() == DEPENDENCY


def current_store() -> str:
    if using_dependency_workspace():
        return DEPENDENCY_WORKSPACE
    store = st.session_state.get(STORE_KEY, st.session_state.get(STANDARD_STORE_MEMO_KEY, MY_MEMORY))
    return store if store in stores() else MY_MEMORY


def prepare_session() -> None:
    """Run at the top of every app run, before any widget is drawn: an unknown workspace or store value
    is replaced (Standard memory, or the remembered store, else My memory), and a store choice that
    Streamlit discarded while its selector was hidden is restored from the plain copy."""
    session = st.session_state
    if WORKSPACE_KEY in session and session[WORKSPACE_KEY] not in ws.WORKSPACES:
        session[WORKSPACE_KEY] = ws.DEFAULT_WORKSPACE
    memo = session.get(STANDARD_STORE_MEMO_KEY)
    fallback = memo if memo in stores() else MY_MEMORY
    if STORE_KEY in session:
        if session[STORE_KEY] not in stores():
            session[STORE_KEY] = fallback
    elif memo in stores():
        session[STORE_KEY] = memo


def remember_store() -> None:
    """Keep the plain copy of the Standard store choice up to date (called whenever the selector is drawn)."""
    if st.session_state.get(STORE_KEY) in stores():
        st.session_state[STANDARD_STORE_MEMO_KEY] = st.session_state[STORE_KEY]


def mark_workspace_switched() -> None:
    """on_change of the workspace selector: the next run opens the new workspace's home page, and no action
    state of the old workspace (ACTION_STATE_PREFIX) is carried over."""
    st.session_state[WORKSPACE_SWITCHED_KEY] = True
    for key in [k for k in st.session_state if str(k).startswith(ACTION_STATE_PREFIX)]:
        del st.session_state[key]


def using_demo() -> bool:
    return current_store() == DEMO_SANDBOX


def current_path():
    """The path of the database being shown, or WorkspaceConfigError if it is not safe to open."""
    return ws.checked_path(current_store())


@st.cache_resource
def get_conn(path: str):
    return db.connect(path)


def conn():
    """The cached connection for the database being shown. Refuses (WorkspaceConfigError) before opening
    anything if that database's path collides with another one."""
    return get_conn(str(current_path()))


@contextmanager
def write_connection(store: str):
    """One complete write operation on `store`'s database: holds WRITE_LOCK throughout and yields a dedicated
    connection (opened here, never shared, closed on exit). Commit inside it with the usual 'with conn:';
    anything left uncommitted when the block ends, normally or by an exception, is rolled back.

    Refuses (WorkspaceConfigError) before taking the lock if the store's path collides with another one.
    An in-memory database (':memory:', tests only) exists only inside its cached connection, so that one is
    used, still under WRITE_LOCK."""
    path = ws.checked_path(store)
    with WRITE_LOCK:
        if str(path) == ":memory:":
            yield get_conn(str(path))
            return
        dedicated = db.connect(path)
        try:
            yield dedicated
        finally:
            try:
                if dedicated.in_transaction:
                    dedicated.rollback()
            finally:
                dedicated.close()


def load_dependency_scenario():
    """Load the dependency scenario's Act 2 state into the Dependency workspace database.

    Uses a dedicated connection (never the shared cached one) and holds WRITE_LOCK, then
    DEPENDENCY_LOAD_LOCK, for the whole load. dependency_scenario.load refuses a database that is not empty or is protected, and copies
    in one transaction under SQLite's write lock. Returns its LoadResult."""
    path = ws.checked_path(DEPENDENCY_WORKSPACE)
    if str(path) == ":memory:":
        raise WorkspaceConfigError("The Dependency workspace is an in-memory database: a dedicated connection "
                                   "would load the scenario into a different, private database.")
    with WRITE_LOCK, DEPENDENCY_LOAD_LOCK:
        dedicated = db.connect(path)
        try:
            return dependency_scenario.load(dedicated)
        finally:
            dedicated.close()
