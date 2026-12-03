"""Regression tests: a reset or demo-replay confirmation is one-time permission.

After every attempt (successful or failed) the confirmation box is unticked again, so a later
click can never wipe a database without a fresh confirmation. Every test points config.DB_PATH and
config.DEMO_DB_PATH at files in a pytest temp folder; the real data/ folder is never opened.
"""
import sqlite3

import pytest
import streamlit as st
from streamlit.testing.v1 import AppTest

from memorymesh import config, db, demo
from memorymesh.memory import ingest

MY_KEY, SANDBOX_KEY, DEMO_KEY = "confirm_reset_my_memory", "confirm_reset_demo_sandbox", "confirm_demo_replay"


@pytest.fixture
def paths(tmp_path, monkeypatch):
    real, sandbox = tmp_path / "real.db", tmp_path / "demo.db"
    monkeypatch.setattr(config, "DB_PATH", real)
    monkeypatch.setattr(config, "DEMO_DB_PATH", sandbox)
    for path, text in [(real, "Server Z uses Python 3.9 in production."),
                       (sandbox, "Server Y uses Python 3.8 in staging.")]:
        conn = db.connect(path)
        ingest(conn, text, "Me", "verified", "2026-01-05", mode="rules")
        conn.close()
    st.cache_resource.clear()
    yield real, sandbox
    st.cache_resource.clear()        # close the app's cached connections to the temp files


def memories(path) -> int:
    conn = sqlite3.connect(str(path))
    try:
        return conn.execute("SELECT COUNT(*) FROM memories").fetchone()[0]
    finally:
        conn.close()


def start_app() -> AppTest:
    at = AppTest.from_file(str(config.ROOT / "app.py"), default_timeout=60).run()
    assert not at.exception
    return at


def reset_button(at):
    return next(b for b in at.sidebar.button if "Reset memory" in b.label)


def load_button(at):
    return next(b for b in at.sidebar.button if "Load demo" in b.label)


# ---------------- My memory ----------------

def test_successful_reset_clears_the_confirmation(paths):
    real, sandbox = paths
    at = start_app()
    assert reset_button(at).disabled
    at.sidebar.checkbox(key=MY_KEY).check().run()
    assert not reset_button(at).disabled
    reset_button(at).click().run()
    assert not at.exception
    assert [s.value for s in at.sidebar.success] == ["Memory cleared in my memory."]
    assert at.sidebar.checkbox(key=MY_KEY).value is False and reset_button(at).disabled
    st.cache_resource.clear()
    assert (memories(real), memories(sandbox)) == (0, 1)               # only the chosen database


def test_confirmation_stays_cleared_across_pages(paths):
    real, _ = paths
    at = start_app()
    at.sidebar.checkbox(key=MY_KEY).check().run()
    reset_button(at).click().run()
    for page in ["Add Memory", "Memory Explorer", "Conflict Centre", "Ask MemoryMesh", "Dashboard"]:
        at.sidebar.radio[1].set_value(page).run()
        assert not at.exception
        assert at.sidebar.checkbox(key=MY_KEY).value is False and reset_button(at).disabled
    assert not at.sidebar.success                                       # the message is shown once only


def test_failed_reset_shows_an_error_and_clears_the_confirmation(paths, monkeypatch):
    real, sandbox = paths

    def locked(conn):
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(db, "reset", locked)
    at = start_app()
    at.sidebar.checkbox(key=MY_KEY).check().run()
    reset_button(at).click().run()
    assert not at.exception
    assert [e.value for e in at.sidebar.error] == ["Memory was NOT cleared in my memory: database is locked"]
    assert not at.sidebar.success
    assert at.sidebar.checkbox(key=MY_KEY).value is False and reset_button(at).disabled
    st.cache_resource.clear()
    assert (memories(real), memories(sandbox)) == (1, 1)


def test_programming_errors_are_not_hidden(paths, monkeypatch):
    real, _ = paths

    def broken(conn):
        raise RuntimeError("a real bug")

    monkeypatch.setattr(db, "reset", broken)
    at = start_app()
    at.sidebar.checkbox(key=MY_KEY).check().run()
    reset_button(at).click().run()
    assert at.exception and "a real bug" in at.exception[0].message                # shown, not swallowed
    assert not at.sidebar.success and not at.sidebar.error
    at.run()                                                                      # the next run, same session
    assert at.sidebar.checkbox(key=MY_KEY).value is False and reset_button(at).disabled
    st.cache_resource.clear()
    assert memories(real) == 1


# ---------------- My memory and Demo sandbox are separate ----------------

def test_confirmations_are_separate_per_database(paths):
    real, sandbox = paths
    at = start_app()
    at.sidebar.checkbox(key=MY_KEY).check().run()
    at.sidebar.radio(key="store").set_value("Demo sandbox").run()
    assert at.sidebar.checkbox(key=SANDBOX_KEY).value is False and reset_button(at).disabled
    at.sidebar.checkbox(key=SANDBOX_KEY).check().run()
    at.sidebar.radio(key="store").set_value("My memory").run()
    assert at.sidebar.checkbox(key=MY_KEY).value is False and reset_button(at).disabled
    st.cache_resource.clear()
    assert (memories(real), memories(sandbox)) == (1, 1)


def test_sandbox_reset_clears_its_confirmation_and_touches_only_the_sandbox(paths):
    real, sandbox = paths
    at = start_app()
    at.sidebar.radio(key="store").set_value("Demo sandbox").run()
    at.sidebar.checkbox(key=SANDBOX_KEY).check().run()
    reset_button(at).click().run()
    assert not at.exception
    assert [s.value for s in at.sidebar.success] == ["Memory cleared in demo sandbox."]
    assert at.sidebar.checkbox(key=SANDBOX_KEY).value is False and reset_button(at).disabled
    st.cache_resource.clear()
    assert (memories(real), memories(sandbox)) == (1, 0)


# ---------------- Demo replay ----------------

def test_demo_replay_clears_its_confirmation(paths):
    real, sandbox = paths
    at = start_app()
    at.sidebar.radio(key="store").set_value("Demo sandbox").run()
    at.sidebar.checkbox(key=DEMO_KEY).check().run()
    load_button(at).click().run()
    assert not at.exception
    assert [s.value for s in at.sidebar.success] == ["Demo loaded into the sandbox: 13 events replayed."]
    assert at.sidebar.checkbox(key=DEMO_KEY).value is False and load_button(at).disabled
    st.cache_resource.clear()
    assert memories(real) == 1 and memories(sandbox) > 1


def test_demo_replay_database_error_shows_an_error_and_clears_its_confirmation(paths, monkeypatch):
    real, sandbox = paths
    calls = []

    def locked(conn, *args, **kwargs):
        calls.append(conn)
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(demo, "replay", locked)
    at = start_app()
    at.sidebar.radio(key="store").set_value("Demo sandbox").run()
    at.sidebar.checkbox(key=DEMO_KEY).check().run()
    load_button(at).click().run()
    assert len(calls) == 1
    assert not at.exception                                                         # an expected database error
    assert [e.value for e in at.sidebar.error] == ["The demo was NOT loaded: database is locked"]  # reported
    assert not at.sidebar.success
    assert at.sidebar.checkbox(key=DEMO_KEY).value is False and load_button(at).disabled
    st.cache_resource.clear()
    assert (memories(real), memories(sandbox)) == (1, 1)


def test_refused_demo_replay_shows_an_error_and_clears_its_confirmation(paths, monkeypatch):
    real, sandbox = paths

    def refuse(conn, *args, **kwargs):
        raise demo.UnsafeDemoTarget("Refusing to replay the demo into this database.")

    monkeypatch.setattr(demo, "replay", refuse)
    at = start_app()
    at.sidebar.radio(key="store").set_value("Demo sandbox").run()
    at.sidebar.checkbox(key=DEMO_KEY).check().run()
    load_button(at).click().run()
    assert not at.exception
    assert [e.value for e in at.sidebar.error] == [
        "The demo was NOT loaded: Refusing to replay the demo into this database."]
    assert at.sidebar.checkbox(key=DEMO_KEY).value is False and load_button(at).disabled
    st.cache_resource.clear()
    assert (memories(real), memories(sandbox)) == (1, 1)
