"""Navigation: every page is registered and loads, and the chosen database survives page switches.

Streamlit resets a widget's value on a page switch unless it has persist_state="session". AppTest does
not model that reset (it was found by driving the real app), so the setting itself is checked here:
without it the app would silently switch from the Demo sandbox back to My memory after any page change.
"""
import ast

import pytest
import streamlit as st
from streamlit.testing.v1 import AppTest

from memorymesh import config

PAGES = ["overview", "capture", "library", "timeline", "graph", "intelligence", "impact", "ask", "settings"]


def test_database_selector_persists_across_page_switches():
    tree = ast.parse((config.ROOT / "app.py").read_text(encoding="utf-8"))
    radios = [call for call in ast.walk(tree)
              if isinstance(call, ast.Call) and getattr(call.func, "attr", "") == "radio"
              and any(k.arg == "key" and ast.unparse(k.value) == "state.STORE_KEY" for k in call.keywords)]
    assert len(radios) == 1
    persist = {k.arg: ast.unparse(k.value) for k in radios[0].keywords}.get("persist_state")
    assert persist == "'session'"


@pytest.fixture
def app(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DB_PATH", tmp_path / "real.db")
    monkeypatch.setattr(config, "DEMO_DB_PATH", tmp_path / "demo.db")
    st.cache_resource.clear()
    yield AppTest.from_file(str(config.ROOT / "app.py"), default_timeout=60).run()
    st.cache_resource.clear()


def test_every_page_loads_on_both_databases(app):
    for store in ("My memory", "Demo sandbox"):
        app.sidebar.radio(key="store").set_value(store).run()
        for page in PAGES:
            app.switch_page(f"app_pages/{page}.py").run()
            assert not app.exception, (store, page, app.exception)
            assert app.title, (store, page)
            demo_marker = any("orange-badge[:material/science: Demo sandbox]" in c.value for c in app.main.caption)
            assert demo_marker is (store == "Demo sandbox"), (store, page)
