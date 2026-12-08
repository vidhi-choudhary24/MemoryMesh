"""The workspace selector and per-workspace navigation in the real app (AppTest).

All three databases are temporary files, each seeded with its own subject so any mix-up shows:
My memory knows Server Mine, the Demo sandbox knows Server Sandbox, the Dependency workspace knows
App Workspace. config.ROOT stays the project folder (the app reads its bundled demo questions there);
data/ is never opened. Rules extraction only; no network.
"""
import ast
import datetime
import hashlib
import re
import sqlite3

import pytest
import streamlit as st
from streamlit.testing.v1 import AppTest

from memorymesh import config, db
from memorymesh.memory import ingest
from ui import navigation as nav
from ui import state

APP = config.ROOT / "app.py"
ALL_PAGES = sorted({path for workspace in nav.PAGES for path in nav.paths(workspace)})
SEEDS = {"mine": "Server Mine uses Python 3.9 in production.",
         "sandbox": "Server Sandbox uses Python 3.8 in staging.",
         "workspace": "App Workspace uses Python 3.11 in production."}
DEMO_BADGE, DEPENDENCY_BADGE = "Demo sandbox]", "Dependency workspace]"


def fingerprint(path) -> str:
    return hashlib.sha256(open(path, "rb").read()).hexdigest()


def rows(path, table="memories") -> int:
    st.cache_resource.clear()                       # release the app's cached connections first
    conn = sqlite3.connect(str(path))
    try:
        return conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
    finally:
        conn.close()


def _paths(tmp_path, monkeypatch, seeded: bool) -> dict:
    paths = {name: tmp_path / f"{name}.db" for name in SEEDS}
    monkeypatch.setattr(config, "DB_PATH", paths["mine"])
    monkeypatch.setattr(config, "DEMO_DB_PATH", paths["sandbox"])
    monkeypatch.setattr(config, "DEPENDENCY_DB_PATH", paths["workspace"])
    monkeypatch.setattr(config, "EXTRACTION_MODE", "rules")
    for name, path in paths.items():
        conn = db.connect(path)
        if seeded:
            ingest(conn, SEEDS[name], "Ops", "verified", "2026-01-05", mode="rules")
        conn.close()
    st.cache_resource.clear()
    return paths


@pytest.fixture
def paths(tmp_path, monkeypatch):
    yield _paths(tmp_path, monkeypatch, seeded=True)
    st.cache_resource.clear()


@pytest.fixture(params=[True, False], ids=["seeded", "empty"])
def any_paths(request, tmp_path, monkeypatch):
    yield _paths(tmp_path, monkeypatch, seeded=request.param)
    st.cache_resource.clear()


def start(session: dict = None) -> AppTest:
    at = AppTest.from_file(str(APP), default_timeout=60)
    for key, value in (session or {}).items():
        at.session_state[key] = value
    at.run()
    assert not at.exception, at.exception
    return at


def choose(at: AppTest, workspace: str) -> AppTest:
    at.sidebar.radio(key=state.WORKSPACE_KEY).set_value(workspace).run()
    assert not at.exception, at.exception
    return at


def kicker(at: AppTest) -> str:
    return at.main.caption[0].value if at.main.caption else ""


def showing(at: AppTest) -> str:
    """The database file the Settings page says it is showing."""
    at.switch_page("app_pages/settings.py").run()
    assert not at.exception, at.exception
    text = " ".join(m.value for m in at.markdown)
    return re.search(r"the file `([^`]+)`", text).group(1)


def store_radios(at: AppTest) -> list:
    return [r for r in at.sidebar.radio if r.key == state.STORE_KEY]


# ---------------- the default and the selector ----------------

def test_standard_memory_is_the_default_workspace(paths):
    at = start()
    selector = at.sidebar.radio(key=state.WORKSPACE_KEY)
    assert selector.value == state.STANDARD
    assert at.sidebar.radio(key=state.STORE_KEY).value == state.MY_MEMORY
    assert kicker(at).startswith("HOME") and DEMO_BADGE not in kicker(at)
    assert showing(at) == "mine.db"


def test_the_workspace_selector_offers_both_workspaces(paths):
    at = start()
    selector = at.sidebar.radio(key=state.WORKSPACE_KEY)
    assert selector.options == ["Standard memory", "Dependency intelligence"] and selector.label == "Workspace"
    tree = ast.parse(APP.read_text(encoding="utf-8"))
    radios = [call for call in ast.walk(tree)
              if isinstance(call, ast.Call) and getattr(call.func, "attr", "") == "radio"
              and any(k.arg == "key" and ast.unparse(k.value) == "state.WORKSPACE_KEY" for k in call.keywords)]
    assert len(radios) == 1
    keywords = {k.arg: ast.unparse(k.value) for k in radios[0].keywords}
    assert keywords.get("persist_state") == "'session'" and keywords.get("on_change") == "state.mark_workspace_switched"


# ---------------- each workspace exposes only its pages, and every one loads ----------------

def test_the_page_lists():
    assert nav.paths(state.STANDARD) == [
        "app_pages/overview.py", "app_pages/capture.py", "app_pages/library.py", "app_pages/timeline.py",
        "app_pages/graph.py", "app_pages/intelligence.py", "app_pages/impact.py", "app_pages/ask.py",
        "app_pages/settings.py"]
    assert nav.paths(state.DEPENDENCY) == [
        "app_pages/dependency_overview.py", "app_pages/capture.py", "app_pages/graph.py",
        "app_pages/dependencies.py", "app_pages/revalidation.py", "app_pages/intelligence.py", "app_pages/ask.py",
        "app_pages/settings.py"]
    assert nav.home_path(state.STANDARD) == "app_pages/overview.py"
    assert nav.home_path(state.DEPENDENCY) == "app_pages/dependency_overview.py"


@pytest.mark.parametrize("workspace, store", [(state.STANDARD, state.MY_MEMORY), (state.STANDARD, state.DEMO_SANDBOX),
                                              (state.DEPENDENCY, None)])
def test_every_page_loads_and_only_the_workspace_pages_exist(any_paths, workspace, store):
    at = start()
    if store:
        at.sidebar.radio(key=state.STORE_KEY).set_value(store).run()
    choose(at, workspace)
    for path in ALL_PAGES:
        if path in nav.paths(workspace):
            at.switch_page(path).run()
            assert not at.exception, (workspace, store, path, at.exception)
            assert at.title, (workspace, store, path)
            assert (DEPENDENCY_BADGE in kicker(at)) is (workspace == state.DEPENDENCY), (path, kicker(at))
            assert (DEMO_BADGE in kicker(at)) is (store == state.DEMO_SANDBOX), (path, kicker(at))
        else:
            with pytest.raises(ValueError, match="Could not find a navigation page"):
                at.switch_page(path)


def test_every_link_on_a_page_points_into_the_same_workspace():
    """A link or page switch to a page the workspace does not have would fail: check every literal target."""
    pattern = re.compile(r"st\.(?:page_link|switch_page)\(\s*\"(app_pages/[^\"]+)\"")
    for workspace in nav.PAGES:
        for path in nav.paths(workspace):
            source = (config.ROOT / path).read_text(encoding="utf-8")
            for target in pattern.findall(source):
                assert target in nav.paths(workspace), (workspace, path, target)
    impact = (config.ROOT / "ui" / "impact.py").read_text(encoding="utf-8").splitlines()
    for number, line in enumerate(impact):
        found = pattern.search(line)
        if found:
            assert f'navigation.available("{found.group(1)}")' in impact[number - 1], (number + 1, line)


# ---------------- switching ----------------

def test_switching_keeps_the_standard_store_and_other_session_state(paths):
    at = start({"unrelated_note": ("kept", 42)})
    at.sidebar.radio(key=state.STORE_KEY).set_value(state.DEMO_SANDBOX).run()
    choose(at, state.DEPENDENCY)
    assert store_radios(at) == [], "the store selector belongs to Standard memory"
    assert at.session_state[state.STANDARD_STORE_MEMO_KEY] == state.DEMO_SANDBOX
    choose(at, state.STANDARD)
    assert at.sidebar.radio(key=state.STORE_KEY).value == state.DEMO_SANDBOX
    assert at.session_state["unrelated_note"] == ("kept", 42)
    assert showing(at) == "sandbox.db"


def test_the_store_choice_survives_even_if_streamlit_discards_the_hidden_widget_value(paths):
    """Streamlit may drop a widget's value while the widget is not drawn; AppTest does not do that by
    itself, so it is done here by hand. The plain copy brings the choice back."""
    at = start()
    at.sidebar.radio(key=state.STORE_KEY).set_value(state.DEMO_SANDBOX).run()
    choose(at, state.DEPENDENCY)
    del at.session_state[state.STORE_KEY]
    choose(at, state.STANDARD)
    assert at.sidebar.radio(key=state.STORE_KEY).value == state.DEMO_SANDBOX
    assert showing(at) == "sandbox.db"


def test_a_switch_opens_the_new_workspace_home_page(paths):
    at = start()
    at.switch_page("app_pages/timeline.py").run()
    choose(at, state.DEPENDENCY)
    assert at.title[0].value == "Dependency *overview*" and DEPENDENCY_BADGE in kicker(at)
    at.switch_page("app_pages/graph.py").run()
    choose(at, state.STANDARD)
    assert kicker(at).startswith("HOME") and DEPENDENCY_BADGE not in kicker(at)
    assert state.WORKSPACE_SWITCHED_KEY not in at.session_state


def test_ordinary_page_changes_do_not_jump_home(paths):
    at = choose(start(), state.DEPENDENCY)
    at.switch_page("app_pages/graph.py").run()
    at.run()
    assert "Connections" in at.title[0].value and DEPENDENCY_BADGE in kicker(at)


# ---------------- routing: each workspace reads and writes only its own database ----------------

def test_every_combination_routes_to_its_own_database(paths):
    at = start()
    assert showing(at) == "mine.db"
    at.sidebar.radio(key=state.STORE_KEY).set_value(state.DEMO_SANDBOX).run()
    assert showing(at) == "sandbox.db"
    choose(at, state.DEPENDENCY)
    assert showing(at) == "workspace.db"
    at.switch_page("app_pages/graph.py").run()
    assert at.selectbox[0].options == ["All", "App Workspace"]
    choose(at, state.STANDARD)
    at.switch_page("app_pages/graph.py").run()
    assert at.selectbox[0].options == ["All", "Server Sandbox"]


def _preview(at: AppTest, text: str) -> AppTest:
    at.switch_page("app_pages/capture.py").run()
    at.text_area[0].set_value(text)
    at.date_input[0].set_value(datetime.date(2026, 7, 1))
    at.get("form_submit_button")[0].click().run()
    assert not at.exception, at.exception
    return at


def test_saving_in_the_dependency_workspace_writes_only_there(paths):
    at = choose(start(), state.DEPENDENCY)
    _preview(at, "App Ledger uses Python 3.12 in production.")
    at.button(key="capture_confirm").click().run()
    assert not at.exception, at.exception
    assert (rows(paths["workspace"]), rows(paths["mine"]), rows(paths["sandbox"])) == (2, 1, 1)


def test_a_preview_made_in_standard_memory_cannot_be_saved_in_the_dependency_workspace(paths):
    at = _preview(start(), "Server Mine migrated to Python 3.12 in production.")
    choose(at, state.DEPENDENCY)
    at.switch_page("app_pages/capture.py").run()
    with pytest.raises(KeyError):
        at.button(key="capture_confirm")
    assert any("unsaved preview for **My memory**" in i.value for i in at.info)
    assert (rows(paths["mine"]), rows(paths["sandbox"]), rows(paths["workspace"])) == (1, 1, 1)


def test_a_preview_made_in_the_dependency_workspace_cannot_be_saved_in_standard_memory(paths):
    at = _preview(choose(start(), state.DEPENDENCY), "App Workspace migrated to Python 3.12 in production.")
    choose(at, state.STANDARD)
    at.switch_page("app_pages/capture.py").run()
    with pytest.raises(KeyError):
        at.button(key="capture_confirm")
    assert any("unsaved preview for **Dependency workspace**" in i.value for i in at.info)
    assert (rows(paths["mine"]), rows(paths["sandbox"]), rows(paths["workspace"])) == (1, 1, 1)


# ---------------- the standard demo and reset controls stay in Standard memory ----------------

STANDARD_CONTROL_KEYS = ["confirm_demo_replay", "confirm_reset_my_memory", "confirm_reset_demo_sandbox"]


def _sidebar_labels(at: AppTest) -> set:
    return {b.label for b in at.sidebar.button} | {e.label for e in at.sidebar.expander}


def test_the_dependency_workspace_has_no_standard_demo_or_reset_controls(paths):
    at = start()
    at.sidebar.radio(key=state.STORE_KEY).set_value(state.DEMO_SANDBOX).run()
    assert {"Load demo scenario", "Reset memory", "Data controls"} <= _sidebar_labels(at)      # present here
    choose(at, state.DEPENDENCY)
    for page in nav.paths(state.DEPENDENCY):
        at.switch_page(page).run()
        assert not ({"Load demo scenario", "Reset memory", "Data controls"} & _sidebar_labels(at)), page
        present = {c.key for c in at.sidebar.checkbox}
        assert not (present & set(STANDARD_CONTROL_KEYS)), (page, present)
        assert store_radios(at) == []
    assert any("Dependency intelligence" in i.value for i in at.sidebar.info)


# ---------------- unsafe or invalid state ----------------

@pytest.mark.parametrize("workspace, store", [("Nope", "Dependency workspace"), (None, 7), (3, None)])
def test_invalid_workspace_or_store_values_fall_back_safely(paths, workspace, store):
    at = start({state.WORKSPACE_KEY: workspace, state.STORE_KEY: store})
    assert at.sidebar.radio(key=state.WORKSPACE_KEY).value == state.STANDARD
    assert at.sidebar.radio(key=state.STORE_KEY).value == state.MY_MEMORY
    assert showing(at) == "mine.db"


def test_a_colliding_dependency_database_stops_before_any_page_runs(paths, monkeypatch):
    monkeypatch.setattr(config, "DEPENDENCY_DB_PATH", paths["mine"])
    before = fingerprint(paths["mine"])
    at = choose(start(), state.DEPENDENCY)
    assert any("same file" in e.value for e in at.sidebar.error)
    assert not at.title, "no page ran"
    choose(at, state.STANDARD)
    assert showing(at) == "mine.db", "the Standard workspace is not blocked"
    st.cache_resource.clear()
    assert fingerprint(paths["mine"]) == before
