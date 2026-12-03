"""Regression test: Memory Explorer shows a memory's original text without a stray '>'.

Both database paths point at files in a pytest temp folder; the real data/ folder is never opened.
"""
import pytest
import streamlit as st
from streamlit.testing.v1 import AppTest

from memorymesh import config, db
from memorymesh.memory import ingest

TEXT = "Server Z uses Python 3.9 in production."


@pytest.fixture
def app(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DB_PATH", tmp_path / "real.db")
    monkeypatch.setattr(config, "DEMO_DB_PATH", tmp_path / "demo.db")
    conn = db.connect(config.DB_PATH)
    ingest(conn, TEXT, "Me", "verified", "2026-01-05", mode="rules")
    conn.close()
    st.cache_resource.clear()
    yield AppTest.from_file(str(config.ROOT / "app.py"), default_timeout=60).run()
    st.cache_resource.clear()        # close the app's cached connection to the temp file


def test_original_text_has_no_stray_quote_marker(app):
    app.sidebar.radio[1].set_value("Memory Explorer").run()
    assert not app.exception
    shown = [m.value for m in app.markdown if m.value.startswith("**Original text:**")]
    assert shown == [f"**Original text:** {TEXT}"]
