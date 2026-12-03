"""Which database the app is showing, and the cached connection to it.

The two databases are kept strictly apart: "My memory" is config.DB_PATH and "Demo sandbox" is
config.DEMO_DB_PATH. The paths are read on every call (not at import), so tests that point config
at temporary files are always respected.
"""
import streamlit as st

from memorymesh import config, db

STORE_KEY = "store"
MY_MEMORY, DEMO_SANDBOX = "My memory", "Demo sandbox"


def stores() -> dict:
    return {MY_MEMORY: config.DB_PATH, DEMO_SANDBOX: config.DEMO_DB_PATH}


@st.cache_resource
def get_conn(path: str):
    return db.connect(path)


def current_store() -> str:
    store = st.session_state.get(STORE_KEY, MY_MEMORY)
    return store if store in stores() else MY_MEMORY


def using_demo() -> bool:
    return current_store() == DEMO_SANDBOX


def conn():
    """The connection for the database chosen in the sidebar."""
    return get_conn(str(stores()[current_store()]))
