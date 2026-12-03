"""Overview: every number comes from the selected database; an empty database shows an empty state.
Temp files only; the real data/ folder is never opened."""
import sqlite3

import pytest
import streamlit as st
from streamlit.testing.v1 import AppTest

from memorymesh import config, db, demo


@pytest.fixture
def paths(tmp_path, monkeypatch):
    real, sandbox = tmp_path / "real.db", tmp_path / "demo.db"
    monkeypatch.setattr(config, "DB_PATH", real)
    monkeypatch.setattr(config, "DEMO_DB_PATH", sandbox)
    conn = db.connect(sandbox)
    for event in demo.load_events():
        demo.run_event(conn, event)
    conn.close()
    st.cache_resource.clear()
    yield real, sandbox
    st.cache_resource.clear()


def expected_tiles(path) -> dict:
    conn = sqlite3.connect(str(path))
    try:
        q = lambda sql: conn.execute(sql).fetchone()[0]
        return {"Total memories": str(q("SELECT COUNT(*) FROM memories")),
                "Active": str(q("SELECT COUNT(*) FROM memories WHERE status = 'active'")),
                "Historical": str(q("SELECT COUNT(*) FROM memories WHERE status IN ('historical', 'corrected')")),
                "Open reviews": str(q("SELECT COUNT(*) FROM memories WHERE status = 'pending_review'")),
                "Entities": str(q("SELECT COUNT(DISTINCT entity_id) FROM memories")),
                "Sources": str(q("SELECT COUNT(*) FROM sources"))}
    finally:
        conn.close()


def test_tiles_match_the_database(paths):
    _, sandbox = paths
    at = AppTest.from_file(str(config.ROOT / "app.py"), default_timeout=60).run()
    at.sidebar.radio(key="store").set_value("Demo sandbox").run()
    assert not at.exception
    tiles = {m.label: m.value for m in at.metric}
    st.cache_resource.clear()
    assert tiles == expected_tiles(sandbox) and tiles["Total memories"] != "0"
    assert len(at.get("vega_lite_chart")) == 2                              # activity and decision split


def test_empty_database_shows_an_empty_state_and_no_charts(paths):
    at = AppTest.from_file(str(config.ROOT / "app.py"), default_timeout=60).run()   # My memory: empty
    assert not at.exception
    assert all(m.value == "0" for m in at.metric)
    assert any("Memory is empty" in m.value for m in at.markdown)
    assert not at.get("vega_lite_chart")
