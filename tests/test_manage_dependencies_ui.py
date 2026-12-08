"""Stage 4E: the "Manage dependencies" page (app_pages/dependencies.py, ui/manage_links.py), driven through the real
app with AppTest. Temporary databases only; rules extraction; no network; data/ is never opened.

The Dependency workspace holds the guided scenario after Act 2: links M5 (App Nimbus -> Server Orion), M6 (App Ledger
-> App Nimbus) and M7 (App Atlas -> Server Orion, staging); M2 and M3 are flagged by Server Orion's change from 3.11
[M1] to 3.12 [M8] through M5 (and M6).
"""
import hashlib
import sqlite3
from pathlib import Path

import pytest
import streamlit as st
from streamlit.testing.v1 import AppTest

from memorymesh import db, dependency_manage as dm
from memorymesh.dependency_impact import trace
from ui import manage_links, state

from test_it_changed_ui import APP, body, make, metrics, ok, text

PAGE = "app_pages/dependencies.py"
WHY = "The deployment manifest no longer lists this runtime."
LINKS = (5, 6, 7)


@pytest.fixture
def paths(tmp_path, monkeypatch):
    yield make(tmp_path, monkeypatch, 2)
    st.cache_resource.clear()


@pytest.fixture
def act1(tmp_path, monkeypatch):
    yield make(tmp_path, monkeypatch, 1)
    st.cache_resource.clear()


def sha(path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def open_page() -> AppTest:
    at = AppTest.from_file(str(APP), default_timeout=60).run()
    at.sidebar.radio(key=state.WORKSPACE_KEY).set_value(state.DEPENDENCY).run()
    at.switch_page(PAGE).run()
    return ok(at)


def keys(at) -> list:
    return [b.key for b in at.button]


def ck(link_id, name):
    return manage_links.card_key(link_id, name)


def fk(kind, link_id, name):
    return manage_links.key(kind, link_id, name)


def cards(*ids) -> list:
    return [k for i in ids for k in (ck(i, "edit"), ck(i, "remove"))]


def rows(path, sql, args=()) -> list:
    c = sqlite3.connect(str(path))
    c.row_factory = sqlite3.Row
    try:
        return [dict(r) for r in c.execute(sql, args)]
    finally:
        c.close()


def status(path, memory_id) -> str:
    return rows(path, "SELECT status FROM memories WHERE id = ?", (memory_id,))[0]["status"]


def open_form(at, kind, link_id=5):
    at.button(key=ck(link_id, kind)).click().run()
    return ok(at)


def fill(at, kind, link_id=5, source="Platform Team", reason=WHY, **edit):
    at.text_input(key=fk(kind, link_id, "source")).set_value(source)
    at.text_area(key=fk(kind, link_id, "reason")).set_value(reason)
    for name, value in edit.items():
        at.selectbox(key=fk(kind, link_id, name)).set_value(value)
    return ok(at.run())


def check(at, kind, link_id=5):
    at.button(key=fk(kind, link_id, "check")).click().run()
    return ok(at)


def confirm(at, kind, link_id=5):
    at.button(key=fk(kind, link_id, "confirm")).click().run()
    return ok(at)


def through_check(kind, link_id=5, **form):
    return check(fill(open_form(open_page(), kind, link_id), kind, link_id, **form), kind, link_id)


def flagged(path) -> list:
    c = db.connect(path)
    try:
        return sorted({i.memory_id for i in trace(c).impacts})
    finally:
        c.close()


# ---------------- the list ----------------

def titles(alerts) -> list:
    return [a.proto.title for a in alerts]


def test_the_list_shows_every_link_with_its_state_and_showing_it_writes_nothing(paths):
    before = {n: sha(p) for n, p in paths.items()}
    at = open_page()
    assert keys(at) == cards(7, 6, 5)                                  # by dependent: App Atlas, App Ledger, App Nimbus
    assert metrics(at) == {"Current links": "3", "Followed": "3", "Need attention": "1", "Carry a change": "2"}
    assert titles(at.main.warning) == ["Nothing to watch yet"]
    assert titles(at.main.info)[:2] == ["Carries an upstream change"] * 2
    page = text(at)
    for line in ("**App Nimbus** depends on **Server Orion** · M5", "**App Ledger** depends on **App Nimbus** · M6",
                 "**App Atlas** depends on **Server Orion** · M7", ":gray-badge[staging]",
                 ":orange-badge[:material/published_with_changes: carries a change]",
                 "**Continues to:** App Ledger [M6]"):
        assert line in page, line
    assert "M2, M3 need revalidation" in body(at.main.info)
    assert {n: sha(p) for n, p in paths.items()} == before


def test_the_filter_narrows_the_list(paths):
    at = open_page()
    at.segmented_control(key=manage_links.FILTER_KEY).set_value(manage_links.SHOW_ATTENTION).run()
    assert keys(ok(at)) == cards(7)
    at.segmented_control(key=manage_links.FILTER_KEY).set_value(manage_links.SHOW_CARRYING).run()
    assert keys(ok(at)) == cards(6, 5)


def test_an_empty_workspace_explains_where_to_start(paths, tmp_path, monkeypatch):
    from memorymesh import config
    empty = tmp_path / "empty.db"
    db.connect(empty).close()
    monkeypatch.setattr(config, "DEPENDENCY_DB_PATH", empty)
    before = sha(empty)
    at = open_page()
    assert "No dependency links yet" in text(at) and keys(at) == [] and not at.metric
    assert sha(empty) == before


def test_broken_links_are_marked_and_explained(paths):
    c = db.connect(paths["workspace"])
    from test_dependency_manage import add
    unknown = add(c, "App Ledger", "depends_on_database_host", "Server Nowhere")
    c.close()
    at = open_page()
    assert "Unknown upstream" in titles(at.main.error)
    assert ":red-badge[:material/link_off: not followed]" in text(at)
    assert metrics(at)["Need attention"] == "2" and metrics(at)["Followed"] == "3"
    assert ck(unknown, "edit") in keys(at)


# ---------------- removal ----------------

def test_remove_check_previews_and_saves_nothing(paths):
    before = sha(paths["workspace"])
    at = through_check(dm.REMOVE)
    [ready] = [i for i in at.main.info if i.proto.title == "Ready to remove the link"]
    assert "App Nimbus depends on Server Orion's Python version · M5" in ready.value
    assert "M5 is kept as history (nothing is deleted)" in ready.value and WHY in ready.value
    assert "**Would no longer be flagged (2)**" in text(at)
    assert at.text_input(key=fk(dm.REMOVE, 5, "source")).disabled                       # locked once checked
    assert keys(at) == cards(7, 6) + [fk(dm.REMOVE, 5, k) for k in ("confirm", "unlock", "cancel")]
    assert sha(paths["workspace"]) == before


def test_confirm_removal_ends_the_link_and_shows_the_actual_result(paths):
    at = confirm(through_check(dm.REMOVE), dm.REMOVE)
    assert titles(at.success) == ["Link removed: M5"]
    assert "kept as history" in body(at.success) and "**No longer flagged (2)**" in text(at)
    assert status(paths["workspace"], 5) == "historical" and flagged(paths["workspace"]) == []
    assert keys(at) == [manage_links.PREFIX + "dismiss"] + cards(7, 6)
    assert metrics(at)["Current links"] == "2" and metrics(at)["Carry a change"] == "0"
    assert "Past links (1)" in [e.label for e in at.expander]
    assert "removed on" in text(at)
    at.button(key=manage_links.PREFIX + "dismiss").click().run()
    assert not ok(at).success and keys(at) == cards(7, 6)


def test_cancel_and_change_inputs_save_nothing(paths):
    before = sha(paths["workspace"])
    at = through_check(dm.REMOVE)
    at.button(key=fk(dm.REMOVE, 5, "unlock")).click().run()
    assert not ok(at).text_input(key=fk(dm.REMOVE, 5, "source")).disabled
    assert at.text_input(key=fk(dm.REMOVE, 5, "source")).value == "Platform Team"         # the inputs stay
    at.button(key=fk(dm.REMOVE, 5, "cancel")).click().run()
    assert keys(ok(at)) == cards(7, 6, 5) and sha(paths["workspace"]) == before


@pytest.mark.parametrize("form, title", [
    ({"reason": "Moved."}, "Reason not accepted: nothing was saved"),
    ({"reason": "I think it was moved somewhere."}, "Reason not accepted: nothing was saved"),
    ({"source": "Rumour Mill"}, "Source not accepted: nothing was saved"),
    ({"source": ""}, "Source not accepted: nothing was saved"),
])
def test_a_refused_removal_is_shown_on_the_form(paths, form, title):
    before = sha(paths["workspace"])
    at = through_check(dm.REMOVE, **form)
    assert titles(at.main.error) == [title] and not at.success
    assert fk(dm.REMOVE, 5, "check") in keys(at) and sha(paths["workspace"]) == before


def test_a_stale_check_is_refused_at_confirm(paths):
    at = through_check(dm.REMOVE)
    c = db.connect(paths["workspace"])
    from memorymesh.memory import ingest
    ingest(c, "Server Orion runs Ubuntu 24.04.", "Platform Team", "verified", "2026-05-01", mode="demo",
           demo_claims=[{"entity": "Server Orion", "attribute": "os_version", "value": "Ubuntu 24.04"}])
    c.close()
    before = sha(paths["workspace"])
    confirm(at, dm.REMOVE)
    assert not at.success and manage_links.STATUS_TITLES[dm.STALE] in titles(at.main.error)
    assert sha(paths["workspace"]) == before and status(paths["workspace"], 5) == "active"
    assert fk(dm.REMOVE, 5, "check") in keys(at)                                         # check it again


# ---------------- editing ----------------

def test_edit_offers_known_subjects_the_four_types_and_the_environments(paths):
    at = open_form(open_page(), dm.EDIT)
    up, kind, scope = (at.selectbox(key=fk(dm.EDIT, 5, n)) for n in ("upstream", "type", "scope"))
    assert up.value == "Server Orion" and up.options == ["App Atlas", "App Ledger", "App Nimbus", "Server Orion"]
    assert kind.value == "depends_on_python_version"
    assert kind.options == ["Python version", "Node.js version", "Database host", "Operating system"]
    assert scope.value == "general" and scope.options == ["every environment", "production", "staging",
                                                          "development", "test"]
    assert "The dependent subject stays **App Nimbus**" in text(at)


def test_confirm_edit_records_the_new_link_and_keeps_the_old(paths):
    at = through_check(dm.EDIT, upstream="App Atlas")
    [ready] = [i for i in at.main.info if i.proto.title == "Ready to save the edited link"]
    assert "**After:** App Nimbus depends on App Atlas's Python version · a new link; M5 is kept as" in ready.value
    confirm(at, dm.EDIT)
    [title] = titles(at.success)
    assert title.startswith("Link edited: M5 → M")
    new_id = int(title.rsplit("M", 1)[1])
    assert status(paths["workspace"], 5) == "historical" and status(paths["workspace"], new_id) == "active"
    assert keys(at) == [manage_links.PREFIX + "dismiss"] + cards(7, 6, new_id)
    assert "**App Nimbus** depends on **App Atlas** · M%d" % new_id in text(at)


@pytest.mark.parametrize("form, title", [
    ({}, manage_links.STATUS_TITLES[dm.NO_CHANGE]),
    ({"upstream": "App Nimbus"}, manage_links.STATUS_TITLES[dm.INVALID]),
])
def test_a_refused_edit_is_shown_on_the_form(paths, form, title):
    before = sha(paths["workspace"])
    at = through_check(dm.EDIT, **form)
    assert titles(at.main.error) == [title] and sha(paths["workspace"]) == before


def test_an_edit_into_an_existing_link_is_refused_as_a_duplicate(paths):
    c = db.connect(paths["workspace"])
    from test_dependency_manage import add
    add(c, "App Nimbus", "depends_on_python_version", "App Atlas")
    c.close()
    at = through_check(dm.EDIT, upstream="App Atlas")
    assert titles(at.main.error) == [manage_links.STATUS_TITLES[dm.DUPLICATE]]


# ---------------- one form at a time, and workspaces ----------------

def test_opening_another_form_closes_the_first(paths):
    at = open_form(open_page(), dm.EDIT)
    at = open_form(at, dm.REMOVE, 6)
    assert at.session_state[manage_links.OPEN_KEY] == (dm.REMOVE, 6)
    assert keys(at) == cards(7) + [fk(dm.REMOVE, 6, "check"), fk(dm.REMOVE, 6, "cancel")] + cards(5)
    assert fk(dm.EDIT, 5, "upstream") not in at.session_state


def test_switching_workspace_forgets_the_open_form_and_changes_nothing(paths):
    before = {n: sha(p) for n, p in paths.items()}
    at = through_check(dm.REMOVE)
    at.sidebar.radio(key=state.WORKSPACE_KEY).set_value(state.STANDARD).run()
    assert not [k for k in ok(at).session_state if str(k).startswith(state.ACTION_STATE_PREFIX)]
    at.sidebar.radio(key=state.WORKSPACE_KEY).set_value(state.DEPENDENCY).run()
    at.switch_page(PAGE).run()
    assert keys(ok(at)) == cards(7, 6, 5)
    assert {n: sha(p) for n, p in paths.items()} == before


def test_removing_every_link_leaves_history_and_an_explanation(paths):
    at = open_page()
    for link_id in (5, 6, 7):
        at = confirm(check(fill(open_form(at, dm.REMOVE, link_id), dm.REMOVE, link_id), dm.REMOVE, link_id),
                     dm.REMOVE, link_id)
        assert titles(at.success) == [f"Link removed: M{link_id}"]
    assert "No current links" in text(at) and "Past links (3)" in [e.label for e in at.expander]
    assert flagged(paths["workspace"]) == []
    c = db.connect(paths["workspace"])
    assert c.execute("SELECT COUNT(*) FROM memories WHERE attribute LIKE 'depends_on%'").fetchone()[0] == 3
    c.close()


def test_the_other_pages_still_work_after_an_edit(paths):
    at = confirm(through_check(dm.EDIT, upstream="App Atlas"), dm.EDIT)
    for page in ("app_pages/dependency_overview.py", "app_pages/graph.py", "app_pages/revalidation.py",
                 "app_pages/ask.py", "app_pages/intelligence.py", "app_pages/capture.py"):
        at.switch_page(page).run()
        assert not at.exception, (page, at.exception)
