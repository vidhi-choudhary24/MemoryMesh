"""Workspaces: which database each one uses, the checks that keep the three apart, connection routing
and caching, switching workspaces, and loading the dependency scenario on a dedicated connection.

Every database is a temporary file: config.ROOT, DB_PATH, DEMO_DB_PATH and DEPENDENCY_DB_PATH are all
pointed into pytest's temporary folder, so no file in data/ is opened.
"""
import hashlib
import os
import sqlite3
import subprocess
import sys
import threading

import pytest
import streamlit as st
from streamlit.testing.v1 import AppTest

from memorymesh import config, db, dependency_scenario
from memorymesh import workspaces as ws
from ui import state

APP = config.ROOT / "app.py"           # read at import, before any test points config.ROOT elsewhere
PROTECTED_NAMES = ["memorymesh.db", "memorymesh_demo.db", "dependency_demo.db", "dependency_demo_sandbox.db"]


def fingerprint(path) -> str:
    return hashlib.sha256(open(path, "rb").read()).hexdigest()


@pytest.fixture
def paths(tmp_path, monkeypatch):
    """Three separate temporary databases; My memory and Demo sandbox exist, the workspace does not yet."""
    (tmp_path / "data").mkdir()
    monkeypatch.setattr(config, "ROOT", tmp_path)
    mine, sandbox, workspace = tmp_path / "mine.db", tmp_path / "sandbox.db", tmp_path / "workspace.db"
    monkeypatch.setattr(config, "DB_PATH", mine)
    monkeypatch.setattr(config, "DEMO_DB_PATH", sandbox)
    monkeypatch.setattr(config, "DEPENDENCY_DB_PATH", workspace)
    for path in (mine, sandbox):
        db.connect(path).close()
    st.cache_resource.clear()
    yield {"mine": mine, "sandbox": sandbox, "workspace": workspace, "root": tmp_path}
    st.cache_resource.clear()


def probe():
    """Runs inside AppTest: reports the workspace, the store and the file behind state.conn()."""
    import streamlit as st

    from ui import state
    out = {"workspace": state.current_workspace(), "store": state.current_store(), "demo": state.using_demo(),
           "dependency": state.using_dependency_workspace()}
    try:
        conn = state.conn()
        out["file"] = [r[2] for r in conn.execute("PRAGMA database_list") if r[1] == "main"][0]
        out["conn"] = id(conn)
    except state.WorkspaceConfigError as exc:
        out["error"] = str(exc)
    st.session_state["probe"] = out


def run(session: dict = None, at: AppTest = None) -> tuple:
    at = at or AppTest.from_function(probe, default_timeout=30)
    for key, value in (session or {}).items():
        at.session_state[key] = value
    at.run()
    assert not at.exception, at.exception
    return at, at.session_state["probe"]


def same(a, b) -> bool:
    return os.path.normcase(os.path.abspath(str(a))) == os.path.normcase(os.path.abspath(str(b)))


# ---------------- configuration ----------------

def test_the_default_dependency_database_is_its_own_file():
    if "MEMORYMESH_DEPENDENCY_DB" in os.environ:
        pytest.skip("MEMORYMESH_DEPENDENCY_DB is set in this environment")
    assert config.DEPENDENCY_DB_PATH == config.ROOT / "data" / "dependency_workspace.db"
    names = {config.DEPENDENCY_DB_PATH.name} | set(PROTECTED_NAMES)
    assert len(names) == 5, "the default is none of the four protected files"


@pytest.mark.parametrize("value, expected", [("data/elsewhere.db", "ROOT/data/elsewhere.db"),
                                             ("ABSOLUTE", "ABSOLUTE")])
def test_memorymesh_dependency_db_sets_the_path(tmp_path, value, expected):
    absolute = str(tmp_path / "absolute.db")
    value = absolute if value == "ABSOLUTE" else value
    code = ("import dotenv; dotenv.load_dotenv = lambda *a, **k: False\n"     # never read a .env file here
            "from memorymesh import config; print(config.DEPENDENCY_DB_PATH)")
    env = {k: v for k, v in os.environ.items() if not k.startswith("MEMORYMESH_")}
    env["MEMORYMESH_DEPENDENCY_DB"] = value
    out = subprocess.run([sys.executable, "-c", code], cwd=config.ROOT, env=env, capture_output=True, text=True,
                         timeout=60, check=True).stdout.strip()
    want = absolute if expected == "ABSOLUTE" else str(config.ROOT / "data" / "elsewhere.db")
    assert same(out, want)


def test_workspaces_and_their_stores():
    assert ws.WORKSPACES == {ws.STANDARD: (ws.MY_MEMORY, ws.DEMO_SANDBOX), ws.DEPENDENCY: (ws.DEPENDENCY_WORKSPACE,)}
    assert ws.DEFAULT_WORKSPACE == ws.STANDARD == state.workspaces()[0]
    assert ws.workspace_of(ws.DEMO_SANDBOX) == ws.STANDARD and ws.workspace_of(ws.DEPENDENCY_WORKSPACE) == ws.DEPENDENCY
    assert state.STORE_KEY == "store" and (state.MY_MEMORY, state.DEMO_SANDBOX) == ("My memory", "Demo sandbox")


# ---------------- keeping the three databases apart ----------------

def test_three_separate_files_have_no_problems(paths):
    assert {store: ws.problems(store) for store in ws.store_paths()} == {s: [] for s in ws.store_paths()}
    assert state.all_stores() == {"My memory": paths["mine"], "Demo sandbox": paths["sandbox"],
                                  "Dependency workspace": paths["workspace"]}
    assert state.stores() == {"My memory": paths["mine"], "Demo sandbox": paths["sandbox"]}


@pytest.mark.parametrize("alias", ["exact", "upper case", "hard link"])
@pytest.mark.parametrize("other", ["DB_PATH", "DEMO_DB_PATH"])
def test_the_dependency_workspace_refuses_to_share_a_file(paths, monkeypatch, alias, other):
    target = getattr(config, other)
    if alias == "exact":
        value = target
    elif alias == "upper case":
        value = str(target).upper()
    else:
        value = paths["root"] / "linked.db"
        try:
            os.link(target, value)
        except OSError as exc:
            pytest.skip(f"hard links are not available here ({exc})")
    monkeypatch.setattr(config, "DEPENDENCY_DB_PATH", value)
    assert ws.problems(ws.DEPENDENCY_WORKSPACE)
    with pytest.raises(ws.WorkspaceConfigError, match="same file"):
        ws.checked_path(ws.DEPENDENCY_WORKSPACE)
    assert ws.problems(ws.MY_MEMORY) == [] and ws.problems(ws.DEMO_SANDBOX) == [], \
        "a wrong optional setting never blocks the Standard workspace"


@pytest.mark.parametrize("name", PROTECTED_NAMES)
def test_the_dependency_workspace_is_never_a_protected_file(paths, monkeypatch, name):
    protected = paths["root"] / "data" / name
    db.connect(protected).close()
    monkeypatch.setattr(config, "DEPENDENCY_DB_PATH", protected)
    with pytest.raises(ws.WorkspaceConfigError, match=name):
        ws.checked_path(ws.DEPENDENCY_WORKSPACE)


def test_the_dependency_workspace_is_never_a_file_made_by_the_demo_script(paths, monkeypatch):
    marked = paths["root"] / "copied_elsewhere.db"
    conn = db.connect(marked)
    conn.execute(f"PRAGMA application_id = {dependency_scenario.DEMO_FILE_MARK}")
    conn.commit()
    conn.close()
    monkeypatch.setattr(config, "DEPENDENCY_DB_PATH", marked)
    with pytest.raises(ws.WorkspaceConfigError, match="dependency_demo.py"):
        ws.checked_path(ws.DEPENDENCY_WORKSPACE)


def test_my_memory_and_the_demo_sandbox_must_differ(paths, monkeypatch):
    monkeypatch.setattr(config, "DEMO_DB_PATH", paths["mine"])
    for store in (ws.MY_MEMORY, ws.DEMO_SANDBOX):
        with pytest.raises(ws.WorkspaceConfigError, match="same file"):
            ws.checked_path(store)


def test_a_file_that_cannot_be_told_apart_is_refused(paths, monkeypatch):
    db.connect(paths["workspace"]).close()

    def unknown(a, b):
        raise PermissionError("access denied")
    monkeypatch.setattr(os.path, "samefile", unknown)
    with pytest.raises(ws.WorkspaceConfigError, match="could not be told apart"):
        ws.checked_path(ws.DEPENDENCY_WORKSPACE)


def test_checking_creates_and_opens_nothing(paths):
    before = sorted(p.name for p in paths["root"].rglob("*"))
    for store in ws.store_paths():
        ws.problems(store)
    assert sorted(p.name for p in paths["root"].rglob("*")) == before


# ---------------- routing the app's connection ----------------

def test_the_default_is_the_standard_workspace_and_my_memory(paths):
    _, out = run()
    assert out["workspace"] == state.STANDARD and out["store"] == state.MY_MEMORY
    assert same(out["file"], paths["mine"]) and not out["demo"] and not out["dependency"]
    assert not paths["workspace"].exists(), "the Standard workspace never creates the dependency database"


def test_the_demo_sandbox_is_still_chosen_with_the_store_key(paths):
    _, out = run({state.STORE_KEY: state.DEMO_SANDBOX})
    assert out["store"] == state.DEMO_SANDBOX and out["demo"] and same(out["file"], paths["sandbox"])


def test_the_dependency_workspace_routes_to_its_own_database(paths):
    _, out = run({state.WORKSPACE_KEY: state.DEPENDENCY, state.STORE_KEY: state.DEMO_SANDBOX})
    assert out["workspace"] == state.DEPENDENCY and out["store"] == state.DEPENDENCY_WORKSPACE
    assert out["dependency"] and not out["demo"]
    assert same(out["file"], paths["workspace"]) and paths["workspace"].exists()


@pytest.mark.parametrize("value", ["Something else", "", None, 3])
def test_an_unknown_workspace_falls_back_to_standard(paths, value):
    _, out = run({state.WORKSPACE_KEY: value})
    assert out["workspace"] == state.STANDARD and same(out["file"], paths["mine"])


def test_switching_workspaces_keeps_the_store_choice_and_other_session_state(paths):
    at, out = run({state.STORE_KEY: state.DEMO_SANDBOX, "ask_last_answer": ("Demo sandbox", "q", "a")})
    assert same(out["file"], paths["sandbox"])
    at, out = run({state.WORKSPACE_KEY: state.DEPENDENCY}, at)
    assert same(out["file"], paths["workspace"])
    assert at.session_state[state.STORE_KEY] == state.DEMO_SANDBOX, "switching does not touch the store choice"
    at, out = run({state.WORKSPACE_KEY: state.STANDARD}, at)
    assert out["store"] == state.DEMO_SANDBOX and same(out["file"], paths["sandbox"])
    assert at.session_state["ask_last_answer"] == ("Demo sandbox", "q", "a")


def test_set_workspace_validates_and_leaves_the_store_alone(paths):
    def script():
        import streamlit as st

        from ui import state
        st.session_state[state.STORE_KEY] = state.DEMO_SANDBOX
        state.set_workspace(state.DEPENDENCY)
        first = (state.current_store(), st.session_state[state.STORE_KEY])
        try:
            state.set_workspace("Nope")
            refused = False
        except ValueError:
            refused = True
        st.session_state["probe"] = {"first": first, "refused": refused, "now": state.current_workspace()}
    at = AppTest.from_function(script, default_timeout=30).run()
    assert not at.exception, at.exception
    assert at.session_state["probe"] == {"first": (state.DEPENDENCY_WORKSPACE, state.DEMO_SANDBOX),
                                         "refused": True, "now": state.DEPENDENCY}


def test_each_database_has_its_own_cached_connection(paths):
    def script():
        import streamlit as st

        from ui import state
        conns = {store: state.get_conn(str(path)) for store, path in state.all_stores().items()}
        again = {store: state.get_conn(str(path)) for store, path in state.all_stores().items()}
        files = {store: [r[2] for r in c.execute("PRAGMA database_list") if r[1] == "main"][0]
                 for store, c in conns.items()}
        st.session_state["probe"] = {"distinct": len({id(c) for c in conns.values()}),
                                     "reused": all(conns[s] is again[s] for s in conns), "files": files}
    at = AppTest.from_function(script, default_timeout=30).run()
    assert not at.exception, at.exception
    out = at.session_state["probe"]
    assert out["distinct"] == 3 and out["reused"]
    assert same(out["files"]["My memory"], paths["mine"]) and same(out["files"]["Demo sandbox"], paths["sandbox"])
    assert same(out["files"]["Dependency workspace"], paths["workspace"])


def test_a_colliding_dependency_workspace_is_refused_before_anything_is_opened(paths, monkeypatch):
    monkeypatch.setattr(config, "DEPENDENCY_DB_PATH", paths["mine"])
    before = fingerprint(paths["mine"])
    _, out = run({state.WORKSPACE_KEY: state.DEPENDENCY})
    assert "same file" in out["error"] and "file" not in out
    _, standard = run()
    assert same(standard["file"], paths["mine"]), "the Standard workspace still opens"
    assert fingerprint(paths["mine"]) == before


# ---------------- loading the scenario: dedicated connection, app-wide lock ----------------

def test_load_uses_a_dedicated_connection_under_the_app_lock(paths, monkeypatch):
    cached = state.get_conn(str(paths["workspace"]))
    seen = {}
    real_load = dependency_scenario.load

    def spy(conn):
        seen["conn"], seen["locked"] = conn, state.DEPENDENCY_LOAD_LOCK.locked()
        return real_load(conn)
    monkeypatch.setattr(dependency_scenario, "load", spy)
    result = state.load_dependency_scenario()
    assert result.memories == 8 and result.flagged == [2, 3]
    assert seen["conn"] is not cached and seen["locked"]
    with pytest.raises(sqlite3.ProgrammingError):
        seen["conn"].execute("SELECT 1")             # closed again afterwards
    assert not state.DEPENDENCY_LOAD_LOCK.locked()
    assert cached.execute("SELECT COUNT(*) FROM memories").fetchone()[0] == 8, "the app's connection sees it"


def test_a_second_load_is_refused_and_changes_nothing(paths):
    state.load_dependency_scenario()
    before = fingerprint(paths["workspace"])
    with pytest.raises(dependency_scenario.UnsafeScenarioTarget, match="not empty"):
        state.load_dependency_scenario()
    assert fingerprint(paths["workspace"]) == before
    assert not state.DEPENDENCY_LOAD_LOCK.locked()


def test_two_loads_at_once_load_the_scenario_once(paths):
    barrier, outcomes = threading.Barrier(2), []

    def go():
        barrier.wait()
        try:
            state.load_dependency_scenario()
            outcomes.append("loaded")
        except dependency_scenario.UnsafeScenarioTarget:
            outcomes.append("refused")
    threads = [threading.Thread(target=go) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(60)
    assert sorted(outcomes) == ["loaded", "refused"]
    check = sqlite3.connect(paths["workspace"])
    try:
        assert check.execute("SELECT COUNT(*) FROM memories").fetchone()[0] == 8
    finally:
        check.close()


def test_load_refuses_a_colliding_workspace_without_touching_anything(paths, monkeypatch):
    monkeypatch.setattr(config, "DEPENDENCY_DB_PATH", paths["sandbox"])
    before = fingerprint(paths["sandbox"])
    with pytest.raises(ws.WorkspaceConfigError):
        state.load_dependency_scenario()
    assert fingerprint(paths["sandbox"]) == before


def test_load_refuses_an_in_memory_workspace(paths, monkeypatch):
    monkeypatch.setattr(config, "DEPENDENCY_DB_PATH", ":memory:")
    with pytest.raises(ws.WorkspaceConfigError, match="in-memory"):
        state.load_dependency_scenario()


# ---------------- the app itself is unchanged ----------------

@pytest.fixture
def app_paths(tmp_path, monkeypatch):
    """For the real app: the three databases are temporary files, but config.ROOT stays the project folder
    (the app reads its bundled demo questions from there)."""
    mine, sandbox, workspace = tmp_path / "mine.db", tmp_path / "sandbox.db", tmp_path / "workspace.db"
    monkeypatch.setattr(config, "DB_PATH", mine)
    monkeypatch.setattr(config, "DEMO_DB_PATH", sandbox)
    monkeypatch.setattr(config, "DEPENDENCY_DB_PATH", workspace)
    st.cache_resource.clear()
    yield {"mine": mine, "sandbox": sandbox, "workspace": workspace}
    st.cache_resource.clear()


def test_the_app_on_every_page_never_touches_the_dependency_database(app_paths):
    paths = app_paths
    at = AppTest.from_file(str(APP), default_timeout=60).run()
    assert not at.exception, at.exception
    for page in ("overview", "capture", "library", "timeline", "graph", "intelligence", "impact", "ask",
                 "settings"):
        at.switch_page(f"app_pages/{page}.py").run()
        assert not at.exception, (page, at.exception)
    assert at.sidebar.radio(key=state.STORE_KEY).options == ["My memory", "Demo sandbox"]
    assert not paths["workspace"].exists()
