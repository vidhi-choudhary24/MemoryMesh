"""Dependency revalidation shown through the support assessment (Phase 3, step C).

The confidence engine is unchanged: dependency_impact supplies its existing `revalidation` input.
In-memory databases for the data tests; temporary files for the page tests (data/ is never opened).
Rules extraction and saved claims only, no AI.
"""
import pytest
import streamlit as st
from streamlit.testing.v1 import AppTest

from memorymesh import config, db, dependency_impact
from memorymesh.confidence import NEEDS_ATTENTION, SUPPORTED, WELL_SUPPORTED, assess
from memorymesh.dependency_impact import assess_memories, assess_memory, revalidation_reasons
from memorymesh.memory import ingest, open_reviews, resolve_review
from memorymesh.preview import state_token
from memorymesh.retrieval import ask
from ui.components import plain

NODE_Q = "What Node.js version does App Nimbus use in production?"


def note(conn, text, date, source="Ops Wiki", trust="verified"):
    report = ingest(conn, text, source, trust, date, mode="rules")
    assert report.error is None and report.outcomes, (text, report.error)
    return report.outcomes[0]


def depend(conn, entity, upstream, date):
    report = ingest(conn, f"{entity} depends on {upstream} for its Python version.", "Ops Wiki", "verified", date,
                    mode="demo", demo_claims=[{"entity": entity, "attribute": "depends_on_python_version",
                                               "value": upstream}])
    assert report.error is None
    return report.outcomes[0].memory_id


def build(conn) -> dict:
    """App Nimbus depends on Server Orion's Python version; Server Vega is unrelated. Nothing changed yet."""
    return {
        "orion": note(conn, "Server Orion uses Python 3.11 in production.", "2026-01-01").memory_id,
        "node": note(conn, "App Nimbus uses Node.js 22 in production.", "2026-01-02").memory_id,
        "vega": note(conn, "Server Vega uses Python 3.10 in production.", "2026-01-03").memory_id,
        "dep": depend(conn, "App Nimbus", "Server Orion", "2026-01-04"),
    }


def migrate(conn, entity="Server Orion", version="3.12", date="2026-03-02"):
    o = note(conn, f"On {date[:8]}01, {entity} migrated to Python {version} in production.", date, "SRE Lead", "normal")
    assert (o.decision.decision, o.decision.sub_type) == ("REPLACE", "supersede")


@pytest.fixture
def conn():
    c = db.connect(":memory:")
    yield c
    c.close()


@pytest.fixture
def ids(conn):
    found = build(conn)
    note(conn, "Server Vega uses Python 3.10 in production.", "2026-01-05", "Config Scanner", "verified")
    return found


def prefixes(a):
    return [r.split(":")[0] for r in a.reasons[:-1]]


# ---------------- labels ----------------

def test_an_affected_memory_needs_attention(conn, ids):
    assert assess_memory(conn, ids["node"]).label == SUPPORTED
    migrate(conn)
    a = assess_memory(conn, ids["node"])
    assert a.label == NEEDS_ATTENTION
    assert a.reasons[0].startswith("Revalidation: Server Orion's Python version (production) changed from 3.11")
    assert a.reasons[-1].startswith("Supported by 1 distinct source")       # the support summary is still given


def test_unaffected_memories_keep_their_labels(conn, ids):
    before = {k: assess_memory(conn, ids[k]).label for k in ("vega", "dep")}
    assert before == {"vega": WELL_SUPPORTED, "dep": SUPPORTED}
    migrate(conn)
    assert {k: assess_memory(conn, ids[k]).label for k in ("vega", "dep")} == before
    assert assess_memory(conn, ids["orion"]).label is None                  # replaced: not current, no label


def test_without_dependencies_labels_equal_the_plain_assessment(conn, ids):
    migrate(conn, "Server Vega", "3.12")                                      # nothing depends on Server Vega
    all_ids = [r[0] for r in conn.execute("SELECT id FROM memories ORDER BY id")]
    combined = assess_memories(conn, all_ids)
    for memory_id in all_ids:
        plain_a = assess(conn, memory_id)
        assert (combined[memory_id].label, combined[memory_id].reasons) == (plain_a.label, plain_a.reasons)


def test_multiple_revalidation_reasons_are_all_listed_once(conn, ids):
    depend(conn, "App Nimbus", "Server Vega", "2026-01-06")
    migrate(conn)
    migrate(conn, "Server Vega", "3.13", "2026-03-03")
    migrate(conn, "Server Orion", "3.13", "2026-04-02")
    a = assess_memory(conn, ids["node"])
    assert a.label == NEEDS_ATTENTION and len(a.revalidation) == 3
    assert len(set(a.revalidation)) == 3 and a.reasons[:3] == a.revalidation
    assert [r.split("'")[0] for r in a.revalidation] == ["Revalidation: Server Orion", "Revalidation: Server Vega",
                                                         "Revalidation: Server Orion"]
    assert not any("Revalidation: Revalidation:" in r for r in a.reasons)
    assert all(r.count("Revalidation:") == 1 for r in a.revalidation)


# ---------------- existing review reasons ----------------

def test_review_reasons_and_revalidation_are_shown_together_and_distinguished(conn, ids):
    migrate(conn)
    conflict = note(conn, "App Nimbus uses Node.js 21 in production.", "2026-03-05", "Team Chat", "normal")
    assert (conflict.decision.decision, conflict.decision.sub_type) == ("REVIEW", "conflict")
    a = assess_memory(conn, ids["node"])
    assert a.label == NEEDS_ATTENTION
    assert prefixes(a) == ["Contradiction", "Revalidation"]
    assert [r.memory_id for r in a.open_reviews] == [conflict.memory_id]


def test_the_review_queue_is_unchanged_and_still_resolves(conn, ids):
    migrate(conn)
    conflict = note(conn, "App Nimbus uses Node.js 21 in production.", "2026-03-05", "Team Chat", "normal")
    queue = [r["id"] for r in open_reviews(conn)]
    assess_memories(conn, [ids["node"], conflict.memory_id])
    assert [r["id"] for r in open_reviews(conn)] == queue == [conflict.memory_id]
    assert assess_memory(conn, conflict.memory_id).label is None             # pending: no label, as before
    resolve_review(conn, conflict.memory_id, "keep_existing")
    a = assess_memory(conn, ids["node"])
    assert prefixes(a) == ["Revalidation"], "the rejection removed the contradiction, not the revalidation"
    assert not a.human_confirmed


# ---------------- clearing ----------------

def test_genuinely_confirming_evidence_clears_revalidation(conn, ids):
    migrate(conn)
    assert assess_memory(conn, ids["node"]).label == NEEDS_ATTENTION
    note(conn, "App Nimbus uses Node.js 22 in production.", "2026-03-06", "Config Scanner", "verified")
    a = assess_memory(conn, ids["node"])
    assert a.revalidation == [] and a.label == WELL_SUPPORTED              # 2 sources, 1 verified


def test_an_unverified_source_repeating_the_value_clears_nothing(conn, ids):
    migrate(conn)
    o = note(conn, "App Nimbus uses Node.js 22 in production.", "2026-03-06", "Random Blog", "unverified")
    assert (o.decision.decision, o.decision.sub_type, o.memory_id) == ("MODIFY", "reinforce", ids["node"])
    a = assess_memory(conn, ids["node"])
    assert a.label == NEEDS_ATTENTION and len(a.revalidation) == 1


def test_a_reviewer_accepting_the_memory_clears_revalidation(conn):
    note(conn, "Server Orion uses Python 3.11 in production.", "2026-01-01")
    depend(conn, "App Nimbus", "Server Orion", "2026-01-02")
    pending = note(conn, "App Nimbus uses Node.js 22 in production.", "2026-01-03", "Random Blog", "unverified")
    assert pending.decision.sub_type == "unverified_new"
    migrate(conn)
    assert assess_memory(conn, pending.memory_id).label is None             # still pending: no label
    resolve_review(conn, pending.memory_id, "accept_new")                     # stamped with the real time
    a = assess_memory(conn, pending.memory_id)
    assert a.revalidation == [] and a.label == WELL_SUPPORTED and a.human_confirmed


# ---------------- one detection per page, read-only ----------------

def test_given_reasons_are_used_without_running_detection(conn, ids, monkeypatch):
    migrate(conn)
    reasons = revalidation_reasons(conn)
    calls = []
    real = dependency_impact.find_impacts
    monkeypatch.setattr(dependency_impact, "find_impacts", lambda c: calls.append(1) or real(c))
    assert assess_memories(conn, [ids["node"]], reasons)[ids["node"]].label == NEEDS_ATTENTION
    assert assess_memory(conn, ids["node"], {}).label == SUPPORTED        # an explicit empty mapping: no flags
    assert calls == []
    assess_memories(conn, [ids["node"], ids["vega"]])
    assert calls == [1], "one detection for the whole call"


def test_assessing_with_dependencies_never_writes(conn, ids):
    migrate(conn)
    token, changes = state_token(conn), conn.total_changes
    assess_memories(conn, [r[0] for r in conn.execute("SELECT id FROM memories")])
    assert state_token(conn) == token and conn.total_changes == changes


# ---------------- in the app ----------------

@pytest.fixture
def app(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DB_PATH", tmp_path / "real.db")
    monkeypatch.setattr(config, "DEMO_DB_PATH", tmp_path / "demo.db")
    c = db.connect(config.DB_PATH)
    found = build(c)
    migrate(c)
    c.close()
    st.cache_resource.clear()
    at = AppTest.from_file(str(config.ROOT / "app.py"), default_timeout=60).run()
    yield at, found
    st.cache_resource.clear()


def page_text(at) -> str:
    return " ".join(m.value for m in at.markdown)


def test_ask_page_shows_needs_attention_and_the_reason_with_one_detection(app, monkeypatch):
    at, found = app
    calls = []
    real = dependency_impact.find_impacts
    monkeypatch.setattr(dependency_impact, "find_impacts", lambda c: calls.append(1) or real(c))
    at.switch_page("app_pages/ask.py").run()
    at.text_input[0].set_value(NODE_Q).run()
    calls.clear()
    next(b for b in at.button if b.label == "Ask").click().run()
    assert not at.exception
    assert calls == [1], "the table, the reasons and the evidence panel share one detection"
    panels = [c.value for c in at.caption if c.value.startswith("EVIDENCE · ")]
    assert panels == [f"EVIDENCE · M{found['node']}"], "the evidence panel rendered once, in the same run"
    assert sum(m.value == "##### Support" for m in at.markdown) == 1
    table = at.dataframe[0].value
    assert list(table["ID"]) == [f"M{found['node']}"] and list(table["Support"]) == ["Needs attention"]
    text = page_text(at)
    assert ":orange-badge[:material/priority_high: Needs attention]" in text
    assert plain("Revalidation: Server Orion's Python version (production) changed from 3.11") in text


def test_ask_answer_text_is_unchanged(app, tmp_path):
    at, _ = app
    at.switch_page("app_pages/ask.py").run()
    at.text_input[0].set_value(NODE_Q).run()
    next(b for b in at.button if b.label == "Ask").click().run()
    c = db.connect(tmp_path / "real.db")
    expected = ask(c, NODE_Q, escape=plain).text
    c.close()
    assert expected in [m.value for m in at.markdown]


def test_evidence_panel_in_the_library_shows_the_revalidation(app):
    at, found = app
    at.switch_page("app_pages/library.py").run()
    next(s for s in at.selectbox if s.label == "Inspect evidence for").set_value(f"M{found['node']}").run()
    assert not at.exception
    text = page_text(at)
    assert "Needs attention" in text
    assert plain(f"App Nimbus depends on Server Orion for its Python version [M{found['dep']}]") in text
    next(s for s in at.selectbox if s.label == "Inspect evidence for").set_value(f"M{found['vega']}").run()
    assert "Needs attention" not in page_text(at)
