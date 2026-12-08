"""Stage 4F: the Connections / Dependency graph page's views, through Streamlit's AppTest. Temporary databases only
(tests/test_it_changed_ui.make): My memory, the sandbox and the dependency workspace after Act 2 of the guided
scenario. Viewing and filtering never write."""
from unittest import mock

import pytest
import streamlit as st
from streamlit.testing.v1 import AppTest

from memorymesh import db
from test_it_changed_ui import APP, dump, make, note, ok, text
from ui import state

PAGE = "app_pages/graph.py"


def key(name, store=state.DEPENDENCY_WORKSPACE):
    assert store in (state.MY_MEMORY, state.DEMO_SANDBOX, state.DEPENDENCY_WORKSPACE)
    return f"{state.ACTION_STATE_PREFIX}graph:{store}:{name}"


SCOPE, FOCUS, ARROWS, INSPECT = key("scope"), key("focus"), key("arrows"), key("inspect")


@pytest.fixture(autouse=True)
def no_ai():
    with mock.patch("memorymesh.llm.requests.post") as post:
        yield
    assert post.call_count == 0


@pytest.fixture
def paths(tmp_path, monkeypatch):
    yield make(tmp_path, monkeypatch, 2)
    st.cache_resource.clear()


def open_graph(workspace=state.DEPENDENCY, store=None) -> AppTest:
    at = AppTest.from_file(str(APP), default_timeout=60).run()
    at.sidebar.radio(key=state.WORKSPACE_KEY).set_value(workspace).run()
    if store is not None:
        at.sidebar.radio(key=state.STORE_KEY).set_value(store).run()
    at.switch_page(PAGE).run()
    return ok(at)


def captions(at) -> list:
    return [c.value for c in at.caption]


def counts(at) -> str:
    return next(c for c in captions(at) if " nodes · " in c)


def summary(at) -> str:
    return next(c for c in captions(at) if "separate group" in c)


def chart(at) -> str:
    return at.get("graphviz_chart")[0].proto.spec


def snapshot(paths) -> dict:
    return {name: (p.read_bytes() if p.exists() else None) for name, p in paths.items()}


# ---------------- defaults ----------------

def test_the_default_view_is_the_whole_graph_with_the_original_controls(paths):
    at = open_graph()
    assert "Connections" in at.title[0].value
    assert at.selectbox[0].label == "Entity" and at.selectbox[0].options == [
        "All", "App Atlas", "App Ledger", "App Nimbus", "Server Orion"]
    assert at.selectbox(key=SCOPE).value == "All environments"
    assert at.selectbox(key=SCOPE).options == ["All environments", "production", "staging", "development", "test"]
    assert at.pills(key=ARROWS).value == ["History", "Dependencies"]
    assert not [s for s in at.segmented_control if s.key == FOCUS]           # only offered for one subject
    assert counts(at) == "12 nodes · 12 connections"
    assert summary(at) == ("4 subjects · 8 memories · 1 history arrow · 3 dependency arrows · "
                           "2 marked for revalidation · 1 separate group")
    assert at.selectbox(key=INSPECT).value is None and not at.get("page_link")


def test_the_one_subject_filter_still_works_as_before(paths):
    at = open_graph()
    at.selectbox[0].set_value("App Nimbus").run()
    ok(at)
    assert at.segmented_control(key=FOCUS).value == "subject"
    assert counts(at) == "4 nodes · 3 connections"                        # App Ledger is not shown
    assert '"M6"' not in chart(at)


# ---------------- views ----------------

def test_a_chain_shows_what_the_subject_depends_on_and_what_depends_on_it(paths):
    at = open_graph()
    at.selectbox[0].set_value("App Nimbus").run()
    at.segmented_control(key=FOCUS).set_value("chain").run()
    ok(at)
    assert ("**App Nimbus** depends on: Server Orion (1 hop). Depends on App Nimbus: App Ledger (1 hop). "
            "Only current dependency links are followed.") in captions(at)
    assert '"M6" -> "M2"' in chart(at) and '"M5" -> "M8"' in chart(at) and '"M4"' not in chart(at)
    at.selectbox[0].set_value("App Ledger").run()
    ok(at)
    assert "Server Orion (2 hops)" in text(at)


def test_an_environment_view_and_hidden_arrows(paths):
    at = open_graph()
    at.selectbox(key=SCOPE).set_value("staging").run()
    ok(at)
    assert summary(at).startswith("4 subjects · 4 memories · 0 history arrows · 3 dependency arrows")
    assert '"M7" -> "E1"' in chart(at) and '"M5" -> "E1"' in chart(at) and '"M1"' not in chart(at)
    at.selectbox(key=SCOPE).set_value("All environments").run()
    at.pills(key=ARROWS).set_value(["History"]).run()
    ok(at)
    assert "1 history arrow · 0 dependency arrows · 2 marked for revalidation" in summary(at)
    assert "depends on ·" not in chart(at) and "replaced" in chart(at) and "Needs revalidation" in chart(at)
    at.pills(key=ARROWS).set_value([]).run()
    ok(at)
    assert "0 history arrows · 0 dependency arrows · 2 marked for revalidation" in summary(at)


def test_a_view_with_nothing_to_draw_says_so(paths):
    at = open_graph()
    at.selectbox[0].set_value("App Atlas").run()
    at.selectbox(key=SCOPE).set_value("development").run()
    ok(at)
    assert "Nothing to draw in this view" in text(at) and not at.get("graphviz_chart")
    assert "Memory is empty" not in text(at)


def test_an_empty_memory_still_says_memory_is_empty(paths):
    paths["workspace"].unlink()
    db.connect(paths["workspace"]).close()
    st.cache_resource.clear()
    at = open_graph()
    assert "Memory is empty" in text(at) and not at.get("graphviz_chart")
    at.selectbox(key=SCOPE).set_value("staging").run()
    ok(at)
    assert "Nothing to draw in this view" in text(at)


# ---------------- inspect ----------------

def test_inspecting_a_flagged_memory_explains_it_and_links_to_the_right_pages(paths):
    at = open_graph()
    at.selectbox(key=INSPECT).set_value("M2").run()
    ok(at)
    assert any("App Nimbus** · Python version = **3.11** · M2" in m.value for m in at.markdown)
    reasons = [w.value for w in at.warning]
    assert reasons and all("Server Orion" in r for r in reasons)
    assert any("M6: App Nimbus relies on M2: 3.11 (Python version)." in m.value for m in at.markdown)
    assert [p.label for p in at.get("page_link")] == ["Impact & revalidation"]   # no timeline in this workspace


def test_inspecting_a_link_and_a_subject(paths):
    at = open_graph()
    at.selectbox(key=INSPECT).set_value("M5").run()
    ok(at)
    assert any("it relies on M8: 3.12 (Python version) of Server Orion" in m.value for m in at.markdown)
    assert "Manage dependencies" in [p.label for p in at.get("page_link")]
    at.selectbox(key=INSPECT).set_value("E1").run()
    ok(at)
    assert any("**Server Orion** · subject" in m.value for m in at.markdown)
    assert not at.get("page_link")


def test_inspect_explains_removed_and_ignored_links(paths):
    from memorymesh import dependency_manage as dm
    from test_graph_views import add, writer_for
    c = db.connect(paths["workspace"])
    assert dm.commit_change(writer_for(paths["workspace"]),
                            dm.prepare_removal(c, 7, "Platform Team", "The manifest shows this.")).ok
    own = add(c, "App Ledger", "depends_on_nodejs_version", "App Ledger")
    c.close()
    at = open_graph()
    assert "(link removed)" in chart(at)
    at.selectbox(key=INSPECT).set_value("M7").run()
    ok(at)
    assert "A person removed this dependency link" in text(at)
    at.selectbox(key=INSPECT).set_value(f"M{own}").run()
    ok(at)
    assert [w.value for w in at.warning] and "itself" in at.warning[0].value


def test_a_memory_gone_since_the_graph_was_drawn_is_reported(paths):
    at = open_graph()
    with mock.patch("memorymesh.db.get_memory", return_value=None):
        at.selectbox(key=INSPECT).set_value("M2").run()
    ok(at)
    assert "This memory is no longer stored" in " ".join(i.value for i in at.info)


def test_a_memory_in_the_standard_workspace_links_to_its_history(paths):
    at = open_graph(state.STANDARD)
    at.selectbox(key=key("inspect", state.MY_MEMORY)).set_value("M1").run()
    ok(at)
    assert [p.label for p in at.get("page_link")] == ["How things changed"]
    assert any("Server Mine** · Python version = **3.11** · M1" in m.value for m in at.markdown)


def test_in_the_standard_workspace_only_its_own_pages_are_offered(paths):
    """My memory can hold a dependency too; Impact & revalidation and Manage dependencies belong to the Dependency
    workspace, so inspecting a flagged memory or a link there offers only How things changed."""
    from test_graph_views import add
    c = db.connect(paths["mine"])
    app = add(c, "App Mine", "python_version", "3.11", when="2026-02-01")
    link = add(c, "App Mine", "depends_on_python_version", "Server Mine", when="2026-02-01")
    note(c, "Server Mine was upgraded to Python 3.12 in production.", "SRE Lead", "normal", "2026-04-01")
    c.close()
    at = open_graph(state.STANDARD)
    assert "Needs revalidation" in chart(at)
    inspect = key("inspect", state.MY_MEMORY)
    for memory_id in (app, link):
        at.selectbox(key=inspect).set_value(f"M{memory_id}").run()
        ok(at)
        assert [p.label for p in at.get("page_link")] == ["How things changed"], memory_id
    at.selectbox(key=inspect).set_value(f"M{app}").run()
    assert [w.value for w in at.warning] and "Server Mine" in at.warning[0].value


def test_a_chosen_node_that_leaves_the_view_is_forgotten(paths):
    at = open_graph()
    at.selectbox(key=INSPECT).set_value("M1").run()
    at.selectbox(key=SCOPE).set_value("staging").run()                  # M1 is production
    ok(at)
    assert at.selectbox(key=INSPECT).value is None


# ---------------- read only, workspaces ----------------

def test_viewing_filtering_and_inspecting_never_write(paths):
    before = {name: dump(p) for name, p in paths.items()}
    raw = snapshot(paths)
    files = sorted(f.name for f in paths["mine"].parent.iterdir())
    at = open_graph()
    steps = (lambda: at.selectbox[0].set_value("App Ledger"),
             lambda: at.segmented_control(key=FOCUS).set_value("chain"),
             lambda: at.selectbox(key=SCOPE).set_value("production"),
             lambda: at.pills(key=ARROWS).set_value(["Dependencies"]),
             lambda: at.selectbox(key=INSPECT).set_value("M3"), lambda: at.selectbox[0].set_value("All"),
             lambda: at.selectbox(key=SCOPE).set_value("staging"))
    for step in steps:
        step()
        at.run()
        ok(at)
    for _ in range(3):                                                    # repeated renders
        at.run()
        ok(at)
    assert {name: dump(p) for name, p in paths.items()} == before and snapshot(paths) == raw
    assert sorted(f.name for f in paths["mine"].parent.iterdir()) == files          # no new database file


def test_switching_workspace_forgets_the_view(paths):
    at = open_graph()
    at.selectbox(key=SCOPE).set_value("staging").run()
    at.selectbox(key=INSPECT).set_value("M4").run()
    ok(at)
    at.sidebar.radio(key=state.WORKSPACE_KEY).set_value(state.STANDARD).run()
    at.switch_page(PAGE).run()
    ok(at)
    assert SCOPE not in at.session_state and INSPECT not in at.session_state       # the switch cleared them
    mine = key("scope", state.MY_MEMORY)
    assert at.selectbox(key=mine).value == "All environments"
    assert at.selectbox(key=key("inspect", state.MY_MEMORY)).value is None
    assert at.selectbox[0].options == ["All", "Server Mine"] and "App Nimbus" not in chart(at)
    at.selectbox(key=mine).set_value("staging").run()
    at.sidebar.radio(key=state.STORE_KEY).set_value(state.DEMO_SANDBOX).run()
    at.switch_page(PAGE).run()
    ok(at)
    assert at.selectbox[0].options == ["All", "Server Sandbox"] and "Server Mine" not in chart(at)
    assert at.selectbox(key=key("scope", state.DEMO_SANDBOX)).value == "All environments"   # its own controls
    at.selectbox(key=key("scope", state.DEMO_SANDBOX)).set_value("production").run()
    ok(at)
    assert "Server Sandbox" in chart(at)
    at.sidebar.radio(key=state.WORKSPACE_KEY).set_value(state.DEPENDENCY).run()
    at.switch_page(PAGE).run()
    ok(at)
    assert at.selectbox(key=SCOPE).value == "All environments" and counts(at) == "12 nodes · 12 connections"
