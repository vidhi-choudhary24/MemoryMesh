"""The preview -> confirm / cancel workflow in the app (AppTest).

Both database paths point at files in a pytest temp folder; the real data/ folder is never opened.
Rules extraction only; no network.
"""
import datetime
import sqlite3

import pytest
import streamlit as st
from streamlit.testing.v1 import AppTest

from memorymesh import config, db
from memorymesh.memory import ingest

MIGRATION = "Server A migrated to Python 3.12 in production on 2026-06-01."


@pytest.fixture
def paths(tmp_path, monkeypatch):
    real, sandbox = tmp_path / "real.db", tmp_path / "demo.db"
    monkeypatch.setattr(config, "DB_PATH", real)
    monkeypatch.setattr(config, "DEMO_DB_PATH", sandbox)
    monkeypatch.setattr(config, "EXTRACTION_MODE", "rules")
    for path in (real, sandbox):
        conn = db.connect(path)
        ingest(conn, "Server A uses Python 3.10 in production.", "Ops", "verified", "2026-01-01", mode="rules")
        conn.close()
    st.cache_resource.clear()
    yield real, sandbox
    st.cache_resource.clear()


def rows(path, table="memories") -> int:
    st.cache_resource.clear()                       # release the app's cached connection first
    conn = sqlite3.connect(str(path))
    try:
        return conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
    finally:
        conn.close()


def preview_on(page: str, text: str = MIGRATION) -> AppTest:
    at = AppTest.from_file(str(config.ROOT / "app.py"), default_timeout=60).run()
    at.switch_page(f"app_pages/{page}.py").run()
    at.text_area[0].set_value(text)
    at.date_input[0].set_value(datetime.date(2026, 7, 1))
    at.get("form_submit_button")[0].click().run()
    assert not at.exception
    return at


def text_of(at) -> str:
    return " ".join(m.value for m in at.markdown) + " ".join(c.value for c in at.caption)


def test_preview_shows_the_real_decision_and_saves_nothing(paths):
    real, _ = paths
    at = preview_on("capture")
    page = text_of(at)
    assert "Not saved yet" in page and "REPLACE · supersede" in page
    values = [m.value for m in at.markdown]
    captions = [c.value for c in at.caption]
    assert "### 3.10" in values and any(c.startswith(":green-badge[Active] M1 · ") for c in captions)   # now
    assert "### 3.12" in values and any(c.startswith(":green-badge[Active] M2 (new) · ") for c in captions)  # after
    assert any(c.startswith(":gray-badge[Historical] M1 · ") for c in captions)    # after: the old value is kept
    assert at.button(key="capture_confirm") and at.button(key="capture_cancel")
    assert rows(real) == 1 and rows(real, "observations") == 1


def test_cancel_discards_the_preview(paths):
    real, _ = paths
    at = preview_on("capture")
    at.button(key="capture_cancel").click().run()
    assert not at.exception
    assert [i.value for i in at.info] == ["Preview discarded. Nothing was saved."]
    with pytest.raises(KeyError):
        at.button(key="capture_confirm")
    assert rows(real) == 1 and rows(real, "observations") == 1


def test_confirm_saves_exactly_once(paths):
    real, sandbox = paths
    at = preview_on("capture")
    at.button(key="capture_confirm").click().run()
    assert not at.exception
    assert [s.value for s in at.success] == ["Saved to memory."]
    with pytest.raises(KeyError):                                        # the confirm button is gone
        at.button(key="capture_confirm")
    at.run()                                                             # a later rerun saves nothing more
    assert rows(real) == 2 and rows(real, "observations") == 2
    assert rows(sandbox) == 1


def test_stale_preview_is_refused(paths):
    real, _ = paths
    at = preview_on("capture")
    conn = db.connect(real)                                              # memory changes after the preview
    ingest(conn, "Server A uses Python 3.11 in production.", "Ops", "verified", "2026-06-15", mode="rules")
    conn.close()
    at.button(key="capture_confirm").click().run()
    assert not at.exception
    assert any("Nothing was saved" in e.value and "Preview again" in e.value for e in at.error)
    assert not at.success
    assert rows(real) == 2 and rows(real, "observations") == 2           # only the other change


def test_preview_cannot_be_saved_into_the_other_database(paths):
    real, sandbox = paths
    at = preview_on("capture")                                           # previewed on My memory
    at.sidebar.radio(key="store").set_value("Demo sandbox").run()
    assert not at.exception
    with pytest.raises(KeyError):
        at.button(key="capture_confirm")
    assert any("unsaved preview for **My memory**" in i.value for i in at.info)
    assert (rows(real), rows(sandbox)) == (1, 1)


def test_impact_page_shows_historical_consequences(paths):
    real, _ = paths
    at = preview_on("impact")
    page = text_of(at)
    assert "Historical consequences" in page
    changes = at.dataframe[0].value.to_dict("records")              # the field-by-field consequences table
    assert {"Memory": "M1", "Value": "3.10", "Field": "status", "Before": "active", "After": "historical"} in changes
    assert {"Memory": "M1", "Value": "3.10", "Field": "valid to", "Before": "—", "After": "2026-06-01"} in changes
    at.button(key="impact_confirm").click().run()
    assert [s.value for s in at.success] == ["Saved to memory."]
    assert rows(real) == 2


def test_text_without_facts_offers_nothing_to_save(paths):
    real, _ = paths
    at = preview_on("capture", "Hello there.")
    assert any("Nothing would be saved" in e.value for e in at.error)
    with pytest.raises(KeyError):
        at.button(key="capture_confirm")
    assert rows(real, "observations") == 1
