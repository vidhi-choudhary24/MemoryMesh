"""Same-day replacement: a value that starts and is replaced on the same day.

Validity periods are half-open, [valid_from, valid_to): a memory is true on day D when
valid_from <= D < valid_to (engine.py, retrieval.py). "Server Z uses Python 3.12 as of 2026-12-03",
then "upgraded ... to Python 3.13 on 2026-12-03", leaves 3.12 with the empty period
[2026-12-03, 2026-12-03): it is kept as history with its provenance, but it is the value on no day,
and 3.13 is the value from 2026-12-03 on. These tests pin that behaviour.
In-memory databases only; no AI.
"""
import pytest
import streamlit as st
from streamlit.testing.v1 import AppTest

from memorymesh import config, db
from memorymesh.evidence import evidence_for
from memorymesh.graph import build_graph
from memorymesh.memory import ingest
from memorymesh.retrieval import ask

OLD = "Server Z (production) uses Python 3.12 as of 2026-12-03."
UPGRADE = "Server Z (production) was upgraded from Python 3.12 to Python 3.13 on 2026-12-03."


def seed(conn):
    ingest(conn, OLD, "Me", "normal", "2026-12-03T20:48:33", mode="rules")
    return ingest(conn, UPGRADE, "Me", "normal", "2026-12-03T21:00:00", mode="rules")


def row(conn, value):
    return conn.execute(db.MEMORY_SELECT + " WHERE m.value = ?", (value,)).fetchone()


@pytest.fixture
def conn():
    c = db.connect(":memory:")
    seed(c)
    yield c
    c.close()


def test_the_old_value_is_kept_as_history_with_an_empty_period(conn):
    old, new = row(conn, "3.12"), row(conn, "3.13")
    assert (old["status"], old["valid_from"], old["valid_to"]) == ("historical", "2026-12-03", "2026-12-03")
    assert old["superseded_at"] == "2026-12-03T21:00:00"                  # when it stopped being believed
    assert old["observation_text"] == OLD                                  # provenance kept
    assert (new["status"], new["valid_from"], new["valid_to"]) == ("active", "2026-12-03", None)
    assert new["observation_text"] == UPGRADE


@pytest.mark.parametrize("day, expected", [("2026-12-02", None), ("2026-12-03", "3.13"), ("2026-12-04", "3.13")])
def test_as_of_queries_follow_the_half_open_period(conn, day, expected):
    answer = ask(conn, f"What Python version did Server Z use in production on {day}?")
    assert answer.query.intent == "as_of" and answer.query.date == day
    assert [r["value"] for r in answer.facts] == ([expected] if expected else [])


def test_current_history_and_belief_queries(conn):
    assert [r["value"] for r in ask(conn, "What Python version does Server Z use in production?").facts] == ["3.13"]
    history = ask(conn, "What was the history of Server Z's Python version in production?")
    assert [r["value"] for r in history.facts] == ["3.12", "3.13"]         # the empty period is still listed
    believed = ask(conn, "What did MemoryMesh believe about Server Z's Python version on 2026-12-03?")
    assert believed.query.intent == "known_at" and [r["value"] for r in believed.facts] == ["3.13"]


def test_evidence_and_graph_handle_the_empty_period(conn):
    old_id = row(conn, "3.12")["id"]
    assert evidence_for(conn, old_id).memory["valid_to"] == "2026-12-03"
    edges = {(a, b, d.get("label")) for a, b, d in build_graph(conn).edges(data=True)}
    assert (f"M{row(conn, '3.13')['id']}", f"M{old_id}", "replaced") in edges


def test_follow_ups_stay_safe(conn):
    again = ingest(conn, UPGRADE, "Me", "normal", "2026-12-03T22:00:00", mode="rules")
    assert [(o.decision.decision, o.decision.sub_type) for o in again.outcomes] == [("MODIFY", "reinforce")]
    # Claiming 3.12 for the same day again conflicts with 3.13: held for a human, never auto-applied
    restated = ingest(conn, "On 2026-12-03 Server Z used Python 3.12 in production.", "Me", "normal",
                      "2026-12-04", mode="rules")
    assert restated.outcomes[0].decision.decision == "REVIEW"
    assert row(conn, "3.13")["status"] == "active"


@pytest.mark.parametrize("page", ["overview", "library", "timeline", "graph", "ask"])
def test_pages_render_the_empty_period_without_errors(tmp_path, monkeypatch, page):
    real = tmp_path / "real.db"
    monkeypatch.setattr(config, "DB_PATH", real)
    monkeypatch.setattr(config, "DEMO_DB_PATH", tmp_path / "demo.db")
    c = db.connect(real)
    seed(c)
    c.close()
    st.cache_resource.clear()
    try:
        at = AppTest.from_file(str(config.ROOT / "app.py"), default_timeout=60).run()
        at.switch_page(f"app_pages/{page}.py").run()
        assert not at.exception
        text = " ".join(m.value for m in at.markdown) + " ".join(c.value for c in at.caption)
        assert "2026-12-03 → 2026-12-03" not in text                       # never shown as a range
        if page == "timeline":
            assert "**3.12**  ·  valid **2026-12-03 (replaced the same day)**" in text and "None" not in text
            assert "**3.13**  ·  valid **2026-12-03 → now**" in text               # normal range unchanged
        if page == "library":                                                    # list view of the archive
            assert "2026-12-03 (replaced the same day) · from Me" in text
            assert "2026-12-03 → now · from Me" in text
    finally:
        st.cache_resource.clear()


# ---------------- Display: "2026-12-03 (replaced the same day)" (presentation only) ----------------

def period_row(valid_from, valid_to, approx=0):
    return {"valid_from": valid_from, "valid_to": valid_to, "valid_from_approx": approx}


@pytest.mark.parametrize("valid_from, valid_to, approx, expected", [
    ("2026-12-03", "2026-12-03", 0, "2026-12-03 (replaced the same day)"),
    ("2026-12-03", "2026-12-03", 1, "2026-12-03 (approx.) (replaced the same day)"),
    ("2026-12-01", "2026-12-03", 0, "2026-12-01 → 2026-12-03"),
    ("2026-12-01", "2026-12-02", 0, "2026-12-01 → 2026-12-02"),            # one day long: still a range
    ("2026-12-03", None, 0, "2026-12-03 → now"),
    ("2026-12-03", None, 1, "2026-12-03 (approx.) → now"),
    (None, "2026-06-01", 0, "unknown → 2026-06-01"),
    (None, None, 0, "unknown → now"),
])
def test_ui_period_wording(valid_from, valid_to, approx, expected):
    from ui.components import valid_period
    assert valid_period(period_row(valid_from, valid_to, approx)) == expected


@pytest.mark.parametrize("valid_from, valid_to, approx, expected", [
    ("2026-12-03", "2026-12-03", 0, "2026-12-03 (replaced the same day)"),
    ("2026-12-03", "2026-12-03", 1, "2026-12-03 (replaced the same day) (start approx.)"),
    ("2026-12-01", "2026-12-03", 0, "2026-12-01 → 2026-12-03"),
    ("2026-12-03", None, 1, "2026-12-03 → now (start approx.)"),
    (None, "2026-06-01", 0, "unknown start → 2026-06-01"),
])
def test_answer_period_wording(valid_from, valid_to, approx, expected):
    from memorymesh.retrieval import _period
    assert _period(period_row(valid_from, valid_to, approx)) == expected


def test_history_answer_uses_the_same_day_wording(conn):
    text = ask(conn, "What was the history of Server Z's Python version in production?").text
    assert "= **3.12** [M1] valid 2026-12-03 (replaced the same day) — historical" in text
    assert "= **3.13** [M2] valid 2026-12-03 → now — active" in text
    assert "2026-12-03 → 2026-12-03" not in text


def test_stored_records_are_not_changed_by_the_display(conn):
    before = [tuple(r) for r in conn.execute("SELECT * FROM memories ORDER BY id")]
    ask(conn, "What was the history of Server Z's Python version in production?")
    from ui.components import valid_period
    [valid_period(r) for r in conn.execute(db.MEMORY_SELECT)]
    assert [tuple(r) for r in conn.execute("SELECT * FROM memories ORDER BY id")] == before
    assert row(conn, "3.12")["valid_to"] == "2026-12-03"                      # the data still says [12-03, 12-03)


def test_evidence_view_says_replaced_the_same_day(tmp_path, monkeypatch):
    real = tmp_path / "real.db"
    monkeypatch.setattr(config, "DB_PATH", real)
    monkeypatch.setattr(config, "DEMO_DB_PATH", tmp_path / "demo.db")
    c = db.connect(real)
    seed(c)
    c.close()
    st.cache_resource.clear()
    try:
        at = AppTest.from_file(str(config.ROOT / "app.py"), default_timeout=60).run()
        at.switch_page("app_pages/library.py").run()
        pick = next(s for s in at.selectbox if s.label == "Inspect evidence for")
        pick.set_value("M1").run()
        text = " ".join(m.value for m in at.markdown)
        assert "**Valid:** 2026-12-03 (replaced the same day)" in text
        assert "- True from **2026-12-03** — **replaced the same day**" in text
        assert f"**Original text:** {OLD}" in text                                # provenance still shown
        assert "Stopped being believed: 2026-12-03T21:00:00" in text
        pick.set_value("M2").run()
        text = " ".join(m.value for m in at.markdown)
        assert "**Valid:** 2026-12-03 → now" in text and "- True from **2026-12-03** to **now**" in text
    finally:
        st.cache_resource.clear()
