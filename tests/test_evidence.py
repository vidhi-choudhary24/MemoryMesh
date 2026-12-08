"""Evidence panel: provenance comes only from stored records, and answers link to it.

In-memory databases for the data tests; temp files for the app tests (the real data/ folder is
never opened). Rules extraction only.
"""
import dataclasses

import pytest
import streamlit as st
from streamlit.testing.v1 import AppTest

from memorymesh import config, db
from memorymesh.evidence import Evidence, evidence_for
from memorymesh.memory import ingest


def build(conn):
    ingest(conn, "Server A uses Python 3.10 in production.", "Ops", "verified", "2026-01-01", mode="rules")    # M1
    ingest(conn, "Server A uses Python 3.10 in production.", "Team", "normal", "2026-02-01", mode="rules")    # reinforce
    ingest(conn, "Server A migrated to Python 3.12 in production on 2026-06-01.", "Ops", "verified",
           "2026-06-02", mode="rules")                                                                       # M2


@pytest.fixture
def conn():
    c = db.connect(":memory:")
    build(c)
    yield c
    c.close()


def test_evidence_lists_every_supporting_observation(conn):
    ev = evidence_for(conn, 1)
    assert ev.memory["value"] == "3.10" and ev.memory["status"] == "historical"
    assert [(s["source_name"], s["source_trust"]) for s in ev.supporting] == [("Ops", "verified"), ("Team", "normal")]
    assert ev.supporting[0]["text"] == "Server A uses Python 3.10 in production."
    assert ev.extraction_method == "rules" and ev.received_at.startswith("2026-01-01")


def test_evidence_includes_decisions_about_and_against_the_memory(conn):
    ev = evidence_for(conn, 1)
    kinds = [(d["decision"], d["sub_type"], d["memory_id"]) for d in ev.decisions]
    assert ("COEXIST", "new_fact", 1) in kinds and ("MODIFY", "reinforce", 1) in kinds
    assert ("REPLACE", "supersede", 2) in kinds                     # the later value that replaced it
    assert any(h["field"] == "status" and h["new_value"] == "historical" for h in ev.history)


def test_new_value_has_its_written_date_and_is_not_estimated(conn):
    ev = evidence_for(conn, 2)
    assert ev.memory["valid_from"] == "2026-06-01" and ev.memory["valid_from_approx"] == 0
    assert ev.memory["valid_to"] is None and ev.memory["superseded_at"] is None


def test_no_invented_fields():
    assert "confidence" not in {f.name for f in dataclasses.fields(Evidence)}


def test_unknown_memory_has_no_evidence(conn):
    assert evidence_for(conn, 999) is None


# ---------------- In the app ----------------

@pytest.fixture
def app(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DB_PATH", tmp_path / "real.db")
    monkeypatch.setattr(config, "DEMO_DB_PATH", tmp_path / "demo.db")
    c = db.connect(config.DB_PATH)
    build(c)
    c.close()
    st.cache_resource.clear()
    yield AppTest.from_file(str(config.ROOT / "app.py"), default_timeout=60).run()
    st.cache_resource.clear()


def page_text(at) -> str:
    return " ".join(m.value for m in at.markdown)


def test_library_shows_the_evidence_panel(app):
    app.switch_page("app_pages/library.py").run()
    details = next(s for s in app.selectbox if s.label == "Inspect evidence for")
    details.set_value("M1").run()
    assert not app.exception
    text = page_text(app)
    assert "**Original text:** Server A uses Python 3.10 in production." in text
    assert "Supported by 2 observation(s) from 2 source(s)" in text
    assert "First source: **Ops** (trust: verified)" in text

def test_evidence_panel_shows_support_assessment(app):
    app.switch_page("app_pages/library.py").run()
    details = next(s for s in app.selectbox if s.label == "Inspect evidence for")
    details.set_value("M2").run()

    assert not app.exception
    text = page_text(app)

    assert "Support" in text
    assert "Supported" in text
    assert "Not 'well supported'" in text
    assert "Sources: **Ops** (verified)" in text
    assert "not confirmed by a reviewer" in text

def test_answer_evidence_can_be_inspected(app):
    app.switch_page("app_pages/ask.py").run()
    app.text_input[0].set_value("What Python version does Server A use in production?").run()
    next(b for b in app.button if b.label == "Ask").click().run()
    assert not app.exception and "[M2]" in page_text(app)
    evidence = app.selectbox(key="ask_evidence")
    assert evidence.options == ["M2"]                                # only memories the answer cites
    assert "**Original text:** Server A migrated to Python 3.12 in production on 2026-06-01." in page_text(app)
    app.run()                                                        # the answer stays while inspecting evidence
    assert "[M2]" in page_text(app)

def test_ask_page_shows_support_reasons(app):
    app.switch_page("app_pages/ask.py").run()
    app.text_input[0].set_value(
        "What Python version does Server A use in production?"
    ).run()

    next(b for b in app.button if b.label == "Ask").click().run()

    assert not app.exception

    text = page_text(app)
    captions = " ".join(c.value for c in app.caption)

    assert "HOW WELL EACH IS SUPPORTED" in captions
    assert "Supported" in text
    assert "Not 'well supported'" in text
    assert "only one source that is not unverified" in text