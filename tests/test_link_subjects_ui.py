"""Phase 2: "Link two subjects" on the Add page (AppTest).

Both database paths point at files in a pytest temp folder; the real data/ folder is never opened. The AI
is never used: extraction is rules-only and the HTTP request is replaced by a mock that every test checks
was never called.
"""
import sqlite3
from unittest import mock

import pytest
import streamlit as st
from streamlit.proto.WidgetStates_pb2 import WidgetState
from streamlit.testing.v1 import AppTest
from streamlit.testing.v1.element_tree import Selectbox

from memorymesh import config, db
from memorymesh.memory import ingest

TDS, IA, ORION = "The Test Database Server", "Inventory Application", "Server Orion"
PY = "depends_on_python_version"
KINDS = ["depends_on_python_version", "depends_on_nodejs_version", "depends_on_database_host",
         "depends_on_os_version"]


def fact(conn, entity, attribute, value, scope, at, text=None, **extra):
    report = ingest(conn, text or f"{entity} {attribute} {value}", "Ops", "verified", at, mode="demo",
                    demo_claims=[{"entity": entity, "attribute": attribute, "value": value, "scope": scope,
                                  **extra}])
    assert not report.error


@pytest.fixture(autouse=True)
def no_ai():
    with mock.patch("memorymesh.llm.requests.post") as post:
        yield
    assert post.call_count == 0, "no AI request may be made"


_LISTED_STATE = Selectbox._widget_state


def _typed_state(self):
    """What the browser sends for a selectbox: the chosen label, or the typed text when it is not in the
    list. AppTest only sends listed labels, so this test-only shim lets a test type a new subject (or, for
    the upstream box, an unknown one) exactly as a user or a modified client could."""
    value = self.value
    if value is None or value in self.options:
        return _LISTED_STATE.fget(self)
    state = WidgetState()
    state.id = self.id
    state.string_value = str(value)
    return state


@pytest.fixture(autouse=True)
def typed_options(monkeypatch):
    monkeypatch.setattr(Selectbox, "_widget_state", property(_typed_state))


@pytest.fixture
def paths(tmp_path, monkeypatch):
    """My memory knows The Test Database Server and Inventory Application; the Demo sandbox only Server Orion."""
    real, sandbox = tmp_path / "real.db", tmp_path / "demo.db"
    monkeypatch.setattr(config, "DB_PATH", real)
    monkeypatch.setattr(config, "DEMO_DB_PATH", sandbox)
    monkeypatch.setattr(config, "EXTRACTION_MODE", "rules")
    conn = db.connect(real)
    fact(conn, TDS, "python_version", "3.12", "production", "2026-12-05T00:01:00")
    fact(conn, IA, "nodejs_version", "22", "production", "2026-12-05T00:01:30")
    conn.close()
    conn = db.connect(sandbox)
    fact(conn, ORION, "python_version", "3.11", "general", "2026-01-05T09:00:00")
    conn.close()
    st.cache_resource.clear()
    yield real, sandbox
    st.cache_resource.clear()


def dump(path) -> list:
    """Every row of every table, read with a separate connection."""
    st.cache_resource.clear()                       # release the app's cached connection first
    conn = sqlite3.connect(str(path))
    try:
        return list(conn.iterdump())
    finally:
        conn.close()


def query(path, sql, params=()):
    st.cache_resource.clear()
    conn = sqlite3.connect(str(path))
    conn.row_factory = sqlite3.Row
    try:
        return [tuple(r) for r in conn.execute(sql, params)]
    finally:
        conn.close()


def app() -> AppTest:
    return AppTest.from_file(str(config.ROOT / "app.py"), default_timeout=60).run()


def link_page(at=None) -> AppTest:
    at = at or app()
    at.switch_page("app_pages/capture.py").run()
    at.segmented_control(key="capture_mode").set_value("link").run()
    assert not at.exception
    return at


def choose(at, key, value):
    """Select an option of a segmented control. Choosing the option that is already selected changes nothing,
    so it is skipped: its label carries the selected-option mark, which AppTest cannot format for itself."""
    control = at.segmented_control(key=key)
    if value is not None and control.value != value:
        control.set_value(value)


def fill(at, dependent=IA, upstream=TDS, kind=None, scope=None, explanation=None, source=None, trust=None):
    if dependent is not None:
        at.selectbox(key="link_dependent").set_value(dependent)
    if upstream is not None:
        at.selectbox(key="link_upstream").set_value(upstream)
    for key, value in (("link_kind", kind), ("link_scope", scope)):
        choose(at, key, value)
    if explanation is not None:
        at.text_area(key="link_explanation").set_value(explanation)
    if source is not None:
        at.text_input(key="link_source").set_value(source)
    if trust is not None:
        at.selectbox(key="link_trust").set_value(trust)
    at.button(key="link_submit").click().run()
    assert not at.exception
    return at


def text_of(at) -> str:
    return " ".join([m.value for m in at.markdown] + [c.value for c in at.caption] + [i.value for i in at.info]
                    + [e.value for e in at.error] + [w.value for w in at.warning] + [s.value for s in at.success])


# ---------------- The page: the note workflow is the default and unchanged ----------------

def test_the_page_opens_on_write_a_note_with_the_note_form_unchanged(paths):
    at = app()
    at.switch_page("app_pages/capture.py").run()
    assert not at.exception
    assert at.segmented_control(key="capture_mode").value == "note"
    assert at.text_area[0].label == "What do you want to remember?"
    assert [s.label for s in at.selectbox] == ["How far to trust them", "How to read it"]
    assert "FOR EXAMPLE" in text_of(at)
    with pytest.raises(KeyError):
        at.selectbox(key="link_dependent")


def test_a_written_note_still_previews_and_saves(paths):
    real, _ = paths
    at = app()
    at.switch_page("app_pages/capture.py").run()
    at.text_area[0].set_value("Server A uses Python 3.12 in production.")
    at.get("form_submit_button")[0].click().run()
    assert "Extracted with: **Rule-based extraction (no AI)**" in text_of(at)
    assert "THE LINK" not in text_of(at)
    at.button(key="capture_confirm").click().run()
    assert at.success and not at.exception
    assert query(real, "SELECT o.extraction_method FROM memories m JOIN entities e ON e.id = m.entity_id "
                       "JOIN observations o ON o.id = m.observation_id WHERE e.name = 'Server A'") == [("rules",)]


# ---------------- The link form ----------------

def test_existing_subjects_populate_both_selections(paths):
    at = link_page()
    assert at.selectbox(key="link_dependent").options == [IA, TDS]
    assert at.selectbox(key="link_upstream").options == [IA, TDS]
    assert at.segmented_control(key="link_kind").value == PY
    assert at.segmented_control(key="link_scope").value == "general"
    assert at.text_input(key="link_source").value == "Me"


def test_an_unknown_upstream_cannot_be_chosen(paths):
    """The upstream box accepts no new options: a name typed or sent for it is discarded."""
    real, _ = paths
    at = link_page()
    assert "Server Nowhere" not in at.selectbox(key="link_upstream").options
    before = dump(real)
    at = fill(at, upstream="Server Nowhere")
    assert at.selectbox(key="link_upstream").value is None
    assert at.error and "Choose the subject it depends on" in at.error[0].value
    assert "link_preview" not in at.session_state
    assert dump(real) == before


def test_preview_shows_the_link_and_saves_nothing(paths):
    real, _ = paths
    before = dump(real)
    at = fill(link_page(), scope="production", explanation="Its ORM pins the Python version.")
    page = text_of(at)
    assert f"**{IA}** depends on **{TDS}**'s Python version in *production*." in page
    assert "Extracted with: **Structured entry (no AI), checked by the rules**" in page
    assert "The link itself is never marked" in page
    held = at.session_state["link_preview"][1]
    assert [(d.decision, d.sub_type, d.entity, d.value) for d in held.decisions] == [
        ("COEXIST", "new_fact", IA, TDS)]
    assert at.button(key="link_confirm").label == "Confirm and save"
    assert held.method == "structured" and held.claims == [
        {"entity": IA, "attribute": PY, "value": TDS, "scope": "production", "valid_from": None,
         "claim_type": "statement"}]
    assert dump(real) == before


def test_the_only_fact_note_is_shown_for_a_dependency_only_subject(paths):
    at = fill(link_page(), dependent="Billing Service", scope="production")
    assert "Billing Service has no other current facts in production, so nothing can be marked" in text_of(at)


def test_a_new_dependent_subject_can_be_linked_and_saved(paths):
    real, _ = paths
    at = fill(link_page(), dependent="Billing Service", scope="production")
    at.button(key="link_confirm").click().run()
    assert at.success and not at.exception
    assert query(real, "SELECT e.name, m.attribute, m.value, m.scope FROM memories m JOIN entities e "
                       "ON e.id = m.entity_id WHERE m.attribute = ?", (PY,)) == [
        ("Billing Service", PY, TDS, "production")]


@pytest.mark.parametrize("dependent, upstream, message", [
    (TDS, TDS, "cannot depend on itself"),
    (None, TDS, "Name the subject that depends on something"),
    (IA, None, "Choose the subject it depends on"),
    ("it", TDS, "does not clearly name a subject"),
    ("x" * 121, TDS, "a subject name can be at most 120 characters"),
])
def test_invalid_links_are_refused_without_a_preview(paths, dependent, upstream, message):
    real, _ = paths
    before = dump(real)
    at = fill(link_page(), dependent=dependent, upstream=upstream)
    assert at.error and message in at.error[0].value and "Nothing was previewed" in at.error[0].value
    assert "link_preview" not in at.session_state
    with pytest.raises(KeyError):
        at.button(key="link_confirm")
    assert dump(real) == before


def test_an_explanation_that_is_too_long_is_refused(paths):
    at = fill(link_page(), explanation="x" * 2000)
    assert at.error and "Shorten the explanation" in at.error[0].value


@pytest.mark.parametrize("kind", KINDS)
def test_every_dependency_type(paths, kind):
    at = fill(link_page(), kind=kind, scope="production")
    held = at.session_state["link_preview"][1]
    assert held.status == "ok" and held.claims[0]["attribute"] == kind


@pytest.mark.parametrize("scope", ["general", "production", "staging", "development", "test"])
def test_every_environment(paths, scope):
    at = fill(link_page(), scope=scope)
    held = at.session_state["link_preview"][1]
    assert held.status == "ok" and held.claims[0]["scope"] == scope


# ---------------- Discard, confirm, and duplicate protection ----------------

def test_discard_saves_nothing(paths):
    real, _ = paths
    before = dump(real)
    at = fill(link_page())
    at.button(key="link_cancel").click().run()
    assert "Preview discarded. Nothing was saved." in text_of(at)
    with pytest.raises(KeyError):
        at.button(key="link_confirm")
    assert dump(real) == before


def test_confirm_saves_exactly_the_previewed_link(paths):
    real, _ = paths
    at = fill(link_page(), scope="production", explanation="Its ORM pins the Python version.",
              source="Platform team", trust="verified")
    held = at.session_state["link_preview"][1]
    at.button(key="link_confirm").click().run()
    assert at.success and not at.exception
    assert any(p.value == "See it in Connections" for p in at.page_link)
    rows = query(real, "SELECT e.name, m.attribute, m.value, m.scope, m.claim_type, m.status, o.text, "
                       "o.extraction_method, s.name, s.trust_level FROM memories m JOIN entities e "
                       "ON e.id = m.entity_id JOIN observations o ON o.id = m.observation_id JOIN sources s "
                       "ON s.id = m.source_id WHERE m.attribute = ?", (PY,))
    assert rows == [(IA, PY, TDS, "production", "statement", "active", held.text, "structured", "Platform team",
                     "verified")]
    assert held.text == (f"{IA} depends on {TDS}'s Python version (production). Its ORM pins the Python "
                         "version.")


def test_a_second_confirmation_cannot_save_twice(paths):
    real, _ = paths
    at = fill(link_page(), scope="production")
    held = at.session_state["link_preview"]
    at.button(key="link_confirm").click().run()
    assert at.success
    after_first = dump(real)
    at.session_state["link_preview"] = held                     # the same preview offered again
    at.run()
    at.button(key="link_confirm").click().run()
    assert at.error and "Nothing was saved" in at.error[0].value
    assert dump(real) == after_first
    assert query(real, "SELECT COUNT(*) FROM memories WHERE attribute = ?", (PY,)) == [(1,)]


# ---------------- Impact, graph, evidence and the Connections route ----------------

def test_a_saved_link_drives_revalidation_in_connections(paths):
    real, _ = paths
    at = fill(link_page(), scope="production")
    at.button(key="link_confirm").click().run()
    conn = db.connect(real)
    fact(conn, TDS, "python_version", "3.13", "production", "2026-12-05T23:00:00",
         text="On 2026-12-05, The Test Database Server was upgraded to Python 3.13 in production.",
         claim_type="update", valid_from="2026-12-05")
    conn.close()
    st.cache_resource.clear()
    at = app()
    at.switch_page("app_pages/graph.py").run()
    assert not at.exception
    dot = at.get("graphviz_chart")[0].proto.spec
    assert "depends on · Python version" in dot and "Needs revalidation" in dot


def test_the_evidence_of_a_saved_link_is_labelled_truthfully(paths):
    real, _ = paths
    at = fill(link_page(), scope="production")
    at.button(key="link_confirm").click().run()
    memory_id = query(real, "SELECT id FROM memories WHERE attribute = ?", (PY,))[0][0]
    at = app()
    at.switch_page("app_pages/ask.py").run()
    assert not at.exception
    from memorymesh import confidence
    conn = db.connect(real)
    assert confidence.assess(conn, memory_id).extraction_basis == confidence.EXTRACTION_BASIS["structured"]
    conn.close()


def test_connections_opens_the_link_form(paths):
    at = app()
    at.switch_page("app_pages/graph.py").run()
    assert not at.exception
    at.button(key="graph_open_link").click().run()
    assert not at.exception
    assert at.segmented_control(key="capture_mode").value == "link"
    assert at.selectbox(key="link_dependent").options == [IA, TDS]


# ---------------- My memory and the Demo sandbox stay separate ----------------

def test_each_database_offers_only_its_own_subjects_and_saves_only_to_itself(paths):
    real, sandbox = paths
    at = link_page()
    at.sidebar.radio(key="store").set_value("Demo sandbox").run()
    assert at.selectbox(key="link_upstream").options == [ORION]
    real_before = dump(real)
    at = fill(at, dependent="App Nimbus", upstream=ORION)
    at.button(key="link_confirm").click().run()
    assert at.success
    assert dump(real) == real_before
    assert query(sandbox, "SELECT e.name, m.value FROM memories m JOIN entities e ON e.id = m.entity_id "
                          "WHERE m.attribute = ?", (PY,)) == [("App Nimbus", ORION)]


def test_a_preview_made_on_one_database_cannot_be_saved_on_the_other(paths):
    real, sandbox = paths
    at = fill(link_page())
    before = dump(real), dump(sandbox)
    at.sidebar.radio(key="store").set_value("Demo sandbox").run()
    assert "You have an unsaved preview for **My memory**" in text_of(at)
    with pytest.raises(KeyError):
        at.button(key="link_confirm")
    assert (dump(real), dump(sandbox)) == before


# ---------------- Phase 2.1: the selected option, the caption, the placeholder, one preview at a time ----------------

CHECK = ":material/check:"


def marked_options(at, key) -> list:
    return [o for o in at.segmented_control(key=key).options if CHECK in o]


def test_the_selected_option_carries_a_check_mark_and_bold_text(paths):
    at = link_page()
    assert marked_options(at, "capture_mode") == [f":green[{CHECK} **Link two subjects**]"]
    assert marked_options(at, "link_kind") == [f":green[{CHECK} **Python version**]"]
    assert marked_options(at, "link_scope") == [f":green[{CHECK} **General (every environment)**]"]
    assert "Node.js version" in at.segmented_control(key="link_kind").options          # others stay plain


def test_the_mark_follows_each_click_without_submitting(paths):
    at = link_page()
    choose(at, "link_kind", "depends_on_os_version")
    at.run()
    choose(at, "link_scope", "staging")
    at.run()
    assert marked_options(at, "link_kind") == [f":green[{CHECK} **Operating system**]"]
    assert marked_options(at, "link_scope") == [f":green[{CHECK} **Staging**]"]
    assert at.segmented_control(key="link_kind").value == "depends_on_os_version"
    assert "link_preview" not in at.session_state                                         # nothing previewed
    choose(at, "capture_mode", "note")
    at.run()
    assert marked_options(at, "capture_mode") == [f":green[{CHECK} **Write a note**]"]
    assert at.text_area[0].label == "What do you want to remember?"


def test_the_marked_labels_change_only_what_is_shown(paths):
    """The values stored in the claim are the plain option values, never the decorated labels."""
    at = fill(link_page(), kind="depends_on_database_host", scope="test")
    claim = at.session_state["link_preview"][1].claims[0]
    assert claim["attribute"] == "depends_on_database_host" and claim["scope"] == "test"


def test_the_explanation_starts_empty_with_a_clearly_marked_example(paths):
    box = link_page().text_area(key="link_explanation")
    assert box.value == ""
    assert box.placeholder == "Optional. For example: its ORM pins the Python version."
    held = fill(link_page()).session_state["link_preview"][1]
    assert held.signal_text == "" and held.text.endswith("Python version.")                # nothing pre-filled


@pytest.mark.parametrize("store, where", [("My memory", "your memory"), ("Demo sandbox", "the demo sandbox")])
def test_the_preview_caption_names_the_store_naturally(paths, store, where):
    at = link_page()
    at.sidebar.radio(key="store").set_value(store).run()
    fill(at, dependent="App Nimbus", upstream=TDS if store == "My memory" else ORION)
    page = text_of(at)
    assert f"Not saved yet. MemoryMesh ran its real engine on a disposable copy of {where}, so {where} has not changed." in page
    assert "copy of my memory" not in page and "copy of demo sandbox" not in page


def note_preview(at, text):
    at.text_area[0].set_value(text)
    at.get("form_submit_button")[0].click().run()
    assert not at.exception
    return at


def test_the_note_preview_caption_names_the_store_too(paths):
    at = app()
    at.switch_page("app_pages/capture.py").run()
    at.sidebar.radio(key="store").set_value("Demo sandbox").run()
    page = text_of(note_preview(at, "Server A uses Python 3.12 in production."))
    assert "disposable copy of the demo sandbox, so the demo sandbox has not changed" in page


def test_a_link_preview_in_the_other_store_is_not_replaced_silently(paths):
    real, sandbox = paths
    at = fill(link_page(), scope="production")                                     # My memory: unsaved preview
    held = at.session_state["link_preview"]
    before = dump(real), dump(sandbox)
    at.sidebar.radio(key="store").set_value("Demo sandbox").run()
    at = fill(at, dependent="App Nimbus", upstream=ORION)                         # try to preview in the sandbox
    warning = " ".join(w.value for w in at.warning)
    assert "Nothing was previewed. You still have an unsaved preview for **My memory**" in warning
    assert "Discard it below to preview this in **Demo sandbox**" in warning
    assert at.session_state["link_preview"] is held                                # kept, not replaced
    assert at.session_state["link_link"]["dependent"] == IA
    assert at.button(key="link_cancel_other").label == "Discard the My memory preview"
    with pytest.raises(KeyError):
        at.button(key="link_confirm")
    assert (dump(real), dump(sandbox)) == before


def test_discarding_the_other_preview_is_explicit_and_saves_nothing(paths):
    real, sandbox = paths
    at = fill(link_page(), scope="production")
    at.sidebar.radio(key="store").set_value("Demo sandbox").run()
    at = fill(at, dependent="App Nimbus", upstream=ORION)
    before = dump(real), dump(sandbox)
    at.button(key="link_cancel_other").click().run()                               # the explicit choice
    assert "Preview discarded. Nothing was saved." in text_of(at)
    assert "link_preview" not in at.session_state and "link_link" not in at.session_state
    assert (dump(real), dump(sandbox)) == before
    at = fill(at, dependent="App Nimbus", upstream=ORION)                         # now it previews
    store, result = at.session_state["link_preview"]
    assert store == "Demo sandbox" and result.claims[0]["value"] == ORION and not at.warning
    assert (dump(real), dump(sandbox)) == before


def test_a_note_preview_in_the_other_store_is_not_replaced_silently(paths):
    real, sandbox = paths
    at = app()
    at.switch_page("app_pages/capture.py").run()
    at = note_preview(at, "Server A uses Python 3.12 in production.")
    held = at.session_state["capture_preview"]
    before = dump(real), dump(sandbox)
    at.sidebar.radio(key="store").set_value("Demo sandbox").run()
    at = note_preview(at, "Server B uses Python 3.11 in production.")
    assert any("unsaved preview for **My memory**" in w.value for w in at.warning)
    assert at.session_state["capture_preview"] is held
    at.button(key="capture_cancel_other").click().run()
    assert "capture_preview" not in at.session_state
    assert (dump(real), dump(sandbox)) == before


def test_a_new_preview_in_the_same_store_still_replaces_the_old_one(paths):
    """One preview at a time is unchanged: previewing again in the same database replaces it, as before."""
    real, _ = paths
    before = dump(real)
    at = fill(link_page(), scope="production")
    at = fill(at, dependent="Billing Service", scope="staging")
    store, result = at.session_state["link_preview"]
    assert store == "My memory" and result.claims[0]["entity"] == "Billing Service" and not at.warning
    assert dump(real) == before


def test_the_archive_view_switch_is_marked_too(paths):
    at = app()
    at.switch_page("app_pages/library.py").run()
    assert not at.exception
    assert marked_options(at, "library_view") == [f":green[{CHECK} **List**]"]
    choose(at, "library_view", "Table")
    at.run()
    assert not at.exception and at.segmented_control(key="library_view").value == "Table"
    assert marked_options(at, "library_view") == [f":green[{CHECK} **Table**]"]
    assert at.dataframe                                                             # the table view is shown
