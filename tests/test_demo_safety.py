"""Regression tests: demo replays must never modify or delete the real database.

Every test points config.DB_PATH and config.DEMO_DB_PATH at files in a pytest temp
folder, so the real data/ folder is never opened.
"""
import hashlib
import importlib.util
import io
import sqlite3
import sys

import pytest

from memorymesh import config, db, demo
from memorymesh.memory import ingest

ROOT = config.ROOT


@pytest.fixture
def paths(tmp_path, monkeypatch):
    real, demo_db = tmp_path / "real.db", tmp_path / "demo.db"
    monkeypatch.setattr(config, "DB_PATH", real)
    monkeypatch.setattr(config, "DEMO_DB_PATH", demo_db)
    conn = db.connect(real)
    ingest(conn, "Server Z uses Python 3.9 in production.", "Me", "verified", "2026-01-05", mode="rules")
    conn.close()
    return real, demo_db


def fingerprint(path):
    """File bytes hash plus every memory row: any change to the database shows up here."""
    conn = db.connect(path)
    rows = [tuple(r) for r in conn.execute("SELECT * FROM memories ORDER BY id")]
    conn.close()
    return hashlib.sha256(path.read_bytes()).hexdigest(), rows


def test_replay_refuses_the_real_database(paths):
    real, _ = paths
    before = fingerprint(real)
    conn = db.connect(real)
    with pytest.raises(demo.UnsafeDemoTarget, match="real database"):
        demo.replay(conn)
    conn.close()
    assert fingerprint(real) == before
    assert before[1], "the seeded memory must still be there"


def test_replay_refuses_any_other_file(paths, tmp_path):
    other = db.connect(tmp_path / "someone_elses.db")
    with pytest.raises(demo.UnsafeDemoTarget, match="not the demo database"):
        demo.replay(other)
    other.close()


def test_demo_replay_writes_only_to_the_demo_database(paths):
    real, demo_db = paths
    before = fingerprint(real)
    conn = demo.connect_demo()
    results = demo.replay(conn)
    conn.close()
    assert len(results) == 13
    assert fingerprint(real) == before
    assert len(fingerprint(demo_db)[1]) > 0


def test_demo_and_real_database_paths_differ_by_default():
    assert config.resolve_db_path("data/memorymesh.db") != config.resolve_db_path("data/memorymesh_demo.db")


def test_relative_database_paths_resolve_from_the_project_folder():
    assert config.resolve_db_path("data/x.db") == ROOT / "data" / "x.db"
    assert config.resolve_db_path(str(ROOT / "y.db")) == ROOT / "y.db"
    assert str(config.resolve_db_path(":memory:")) == ":memory:"


# ---------- scripts/run_demo.py ----------

def _load_run_demo():
    spec = importlib.util.spec_from_file_location("run_demo", ROOT / "scripts" / "run_demo.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def empty_paths(tmp_path, monkeypatch):
    """Both database paths point at files that do not exist yet."""
    real, demo_db = tmp_path / "real.db", tmp_path / "demo.db"
    monkeypatch.setattr(config, "DB_PATH", real)
    monkeypatch.setattr(config, "DEMO_DB_PATH", demo_db)
    return real, demo_db


@pytest.fixture
def opened(monkeypatch):
    """Records every database path the code under test opens, and the connections."""
    log = {"paths": [], "conns": []}
    real_connect = db.connect

    def spy(db_path=None):
        conn = real_connect(db_path)
        log["paths"].append(str(db_path or config.DB_PATH))
        log["conns"].append(conn)
        return conn

    monkeypatch.setattr(db, "connect", spy)
    return log


def _is_closed(conn) -> bool:
    try:
        conn.execute("SELECT 1")
    except sqlite3.ProgrammingError:
        return True
    return False


def test_run_demo_script_opens_only_the_demo_database(paths, opened, monkeypatch, capsys):
    real, demo_db = paths
    before = fingerprint(real)
    opened["paths"].clear(), opened["conns"].clear()   # ignore the test's own fingerprint read
    monkeypatch.setattr(sys, "argv", ["run_demo.py", "--yes"])
    _load_run_demo().main()
    assert "Events: 13/13" in capsys.readouterr().out
    assert opened["paths"] == [str(demo_db)]          # the real database is never even opened
    assert all(_is_closed(c) for c in opened["conns"])
    assert fingerprint(real) == before
    assert len(fingerprint(demo_db)[1]) > 0


def test_run_demo_script_creates_no_real_database(empty_paths, monkeypatch, capsys):
    real, demo_db = empty_paths
    monkeypatch.setattr(sys, "argv", ["run_demo.py", "--yes"])
    _load_run_demo().main()
    assert demo_db.exists()
    assert not real.exists()


@pytest.mark.parametrize("answer", [None, "n", "", "maybe"])
def test_run_demo_script_cancel_creates_and_opens_nothing(empty_paths, opened, monkeypatch, capsys, answer):
    """None = no terminal to ask in; the others are typed answers that are not 'yes'."""
    real, demo_db = empty_paths
    monkeypatch.setattr(sys, "argv", ["run_demo.py"])
    if answer is None:
        monkeypatch.setattr(sys, "stdin", io.StringIO(""))      # not a terminal
    else:
        monkeypatch.setattr(sys.stdin, "isatty", lambda: True, raising=False)
        monkeypatch.setattr("builtins.input", lambda prompt="": answer)
    _load_run_demo().main()
    assert "Cancelled" in capsys.readouterr().out
    assert opened["paths"] == []
    assert not real.exists() and not demo_db.exists()


def test_run_demo_script_cancel_leaves_existing_databases_unchanged(paths, opened, monkeypatch, capsys):
    real, demo_db = paths
    conn = db.connect(demo_db)
    ingest(conn, "Server Q uses Python 3.11 in staging.", "Me", "normal", "2026-02-01", mode="rules")
    conn.close()
    before_real, before_demo = fingerprint(real), fingerprint(demo_db)
    opened["paths"].clear()

    monkeypatch.setattr(sys, "argv", ["run_demo.py"])
    monkeypatch.setattr(sys, "stdin", io.StringIO(""))
    _load_run_demo().main()
    assert "Cancelled" in capsys.readouterr().out
    assert opened["paths"] == []
    assert fingerprint(real) == before_real
    assert fingerprint(demo_db) == before_demo


def test_run_demo_script_closes_the_connection_when_replay_fails(empty_paths, opened, monkeypatch):
    real, _ = empty_paths

    def broken_replay(*args, **kwargs):
        raise RuntimeError("replay failed halfway")

    monkeypatch.setattr(demo, "replay", broken_replay)
    monkeypatch.setattr(sys, "argv", ["run_demo.py", "--yes"])
    with pytest.raises(RuntimeError, match="halfway"):
        _load_run_demo().main()
    assert len(opened["conns"]) == 1 and _is_closed(opened["conns"][0])
    assert not real.exists()


# ---------- the Streamlit app ----------

def test_app_load_demo_only_touches_the_sandbox(paths):
    from streamlit.testing.v1 import AppTest

    real, demo_db = paths
    before = fingerprint(real)
    at = AppTest.from_file(str(ROOT / "app.py"), default_timeout=60).run()
    assert not at.exception

    # On "My memory" the demo button is not offered at all
    assert not [b for b in at.sidebar.button if "Load demo" in b.label]

    # In the sandbox the button exists but is disabled until the box is ticked
    at.sidebar.radio(key="store").set_value("Demo sandbox").run()
    load = next(b for b in at.sidebar.button if "Load demo" in b.label)
    assert load.disabled

    next(c for c in at.sidebar.checkbox if "demo sandbox" in c.label).check().run()
    next(b for b in at.sidebar.button if "Load demo" in b.label).click().run()
    assert not at.exception
    assert any("sandbox" in s.value for s in at.sidebar.success)

    import streamlit as st
    st.cache_resource.clear()        # drop the app's cached connections to the temp files
    assert fingerprint(real) == before
    assert len(fingerprint(demo_db)[1]) > 0
