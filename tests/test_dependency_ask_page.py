"""Stage 4G: the Ask page with dependency questions, through Streamlit's AppTest. Temporary databases only
(tests/test_it_changed_ui.make): My memory, the sandbox and the Dependency workspace after Act 2 of the guided
scenario. Asking never writes; no AI request is made."""
from unittest import mock

import pytest
import streamlit as st
from streamlit.testing.v1 import AppTest

from memorymesh import db, demo, dependency_manage as dm
from memorymesh.retrieval import ask
from test_dependency_ask import writer_for
from test_it_changed_ui import APP, dump, make, ok
from ui import components as ui
from ui import state

PAGE = "app_pages/ask.py"


@pytest.fixture(autouse=True)
def no_ai():
    with mock.patch("memorymesh.llm.requests.post") as post:
        yield
    assert post.call_count == 0


@pytest.fixture
def paths(tmp_path, monkeypatch):
    yield make(tmp_path, monkeypatch, 2)
    st.cache_resource.clear()


def open_ask(workspace=state.DEPENDENCY) -> AppTest:
    at = AppTest.from_file(str(APP), default_timeout=60).run()
    at.sidebar.radio(key=state.WORKSPACE_KEY).set_value(workspace).run()
    at.switch_page(PAGE).run()
    return ok(at)


def examples(at) -> list:
    groups = at.get("button_group")
    assert len(groups) == 1
    return [o.content for o in groups[0].proto.options]


def put(at, question) -> AppTest:
    at.text_input[0].set_value(question).run()
    next(b for b in at.button if b.label == "Ask").click().run()
    return ok(at)


def expected(path, question) -> str:
    c = db.connect(path)
    try:
        return ask(c, question, escape=ui.plain).text
    finally:
        c.close()


def test_the_dependency_workspace_offers_its_own_examples(paths):
    at = open_ask()
    assert examples(at) == [q["question"] for q in demo.load_dependency_questions()]
    assert at.text_input[0].placeholder == "What does App Nimbus depend on?"


def test_the_standard_workspace_keeps_its_examples(paths):
    at = open_ask(state.STANDARD)
    assert examples(at) == [q["question"] for q in demo.load_questions()]
    assert at.text_input[0].placeholder == "What Python version does Server A use in production?"


@pytest.mark.parametrize("question, ids", [
    ("Why does App Ledger need revalidation?", [3, 5, 6, 1, 8]),
    ("What would be affected if Server Orion's Python version changed?", [8, 2, 5, 3, 6]),
    ("Which applications depend on Server Orion?", [5, 7]),
])
def test_a_dependency_answer_shows_its_text_support_table_and_evidence(paths, question, ids):
    before = dump(paths["workspace"])
    at = put(open_ask(), question)
    assert expected(paths["workspace"], question) in [m.value for m in at.markdown]
    table = at.dataframe[0].value
    assert list(table["ID"]) == [f"M{i}" for i in ids]
    assert at.selectbox(key="ask_evidence").options == [f"M{i}" for i in ids]
    assert [c.value for c in at.caption if c.value.startswith("EVIDENCE · ")] == [f"EVIDENCE · M{ids[0]}"]
    if 3 in ids:
        assert dict(zip(table["ID"], table["Support"]))["M3"] == "Needs attention"
    assert dump(paths["workspace"]) == before, "asking wrote nothing"


def test_an_ended_link_is_shown_as_not_current(paths):
    c = db.connect(paths["workspace"])
    removal = dm.prepare_removal(c, 7, "Platform Team", "The deployment manifest shows this.")
    assert dm.commit_change(writer_for(paths["workspace"]), removal).ok
    c.close()
    at = put(open_ask(), "Which dependency links were removed or edited?")
    table = at.dataframe[0].value
    assert list(table["ID"]) == ["M7"] and list(table["Support"]) == ["Not current"]


def test_a_clarification_uses_no_memory(paths):
    at = put(open_ask(), "What does it depend on?")
    assert any(m.value.startswith("Which subject do you mean?") for m in at.markdown)
    assert not at.dataframe and "No memory was used, so there is no evidence to show." in [c.value for c in at.caption]
