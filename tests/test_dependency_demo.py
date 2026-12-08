"""scripts/dependency_demo.py: the isolated dependency demonstration.

Every test uses an in-memory database or pytest's temporary folder. The configured memory and demo
databases are pointed at temporary files, so data/memorymesh.db and data/memorymesh_demo.db are never
opened; one test checks that the data folder is unchanged after the default run.
"""
import datetime
import hashlib
import importlib.util
import os
import socket
import sqlite3
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

import pytest
import requests
import streamlit as st
from streamlit.testing.v1 import AppTest

from memorymesh import config, db, dependency_impact, extractor, llm, retrieval
from memorymesh.graph import build_graph
from memorymesh.preview import state_token


def load_script():
    spec = importlib.util.spec_from_file_location("dependency_demo", config.ROOT / "scripts" / "dependency_demo.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


dd = load_script()


def fingerprint(path) -> str:
    return hashlib.sha256(open(path, "rb").read()).hexdigest()


def act2_state():
    conn, check = db.connect(":memory:"), dd.Checks(lambda line: None)
    with dd.network_guard():
        dd.act1(conn, check)
        dd.act2(conn, check)
    assert check.ok, [text for ok, text in check.results if not ok]
    return conn


@pytest.fixture
def real(tmp_path, monkeypatch):
    """Stand-ins for your memory and the demo database, with content, so fingerprints mean something."""
    paths = tmp_path / "real.db", tmp_path / "demo.db"
    for path in paths:
        conn = db.connect(path)
        dd.ingest(conn, "Server A uses Python 3.10 in production.", "Ops", "verified", "2026-01-01", mode="rules")
        conn.close()
    monkeypatch.setattr(config, "DB_PATH", paths[0])
    monkeypatch.setattr(config, "DEMO_DB_PATH", paths[1])
    monkeypatch.setattr(config, "EXTRACTION_MODE", "rules")
    before = {p: fingerprint(p) for p in paths}
    st.cache_resource.clear()
    yield paths
    st.cache_resource.clear()
    assert {p: fingerprint(p) for p in paths} == before, "the stand-in real databases were changed"


@pytest.fixture
def saved(real, tmp_path):
    """The Act 2 state saved by save() into the temporary folder."""
    out, sandbox = tmp_path / "dependency_demo.db", tmp_path / "dependency_demo_sandbox.db"
    assert dd.save(out, sandbox, out=lambda line: None) == 0
    return out, sandbox


# ---------------- the scenario ----------------

def test_act1_stores_the_baseline_without_flags():
    conn, check = db.connect(":memory:"), dd.Checks(lambda line: None)
    with dd.network_guard():
        dd.act1(conn, check)
    assert check.ok, [text for ok, text in check.results if not ok]
    rows = conn.execute("SELECT id, attribute, value, scope, status FROM memories ORDER BY id").fetchall()
    assert [tuple(r) for r in rows] == [
        (1, "python_version", "3.11", "production", "active"), (2, "python_version", "3.11", "production", "active"),
        (3, "python_version", "3.11", "production", "active"), (4, "python_version", "3.11", "staging", "active"),
        (5, "depends_on_python_version", "Server Orion", "general", "active"),
        (6, "depends_on_python_version", "App Nimbus", "general", "active"),
        (7, "depends_on_python_version", "Server Orion", "staging", "active")]
    assert dependency_impact.revalidation_reasons(conn) == {}


def test_act2_flags_only_nimbus_and_ledger():
    conn = act2_state()
    reasons = dependency_impact.revalidation_reasons(conn)
    assert sorted(reasons) == [2, 3]
    assert "changed from 3.11 [M1] to 3.12 [M8]" in reasons[2][0]
    assert "App Nimbus depends on Server Orion for its Python version [M5]" in reasons[2][0]
    assert "through App Nimbus" in reasons[3][0] and "dependencies M6, M5" in reasons[3][0]
    labels = {m: a.label for m, a in dependency_impact.assess_memories(conn, [2, 3, 4]).items()}
    assert labels == {2: "needs_attention", 3: "needs_attention", 4: "supported"}


def test_act2_rewrites_nothing():
    conn, check = db.connect(":memory:"), dd.Checks(lambda line: None)
    with dd.network_guard():
        dd.act1(conn, check)
        before = [tuple(r) for r in conn.execute("SELECT * FROM memories WHERE id IN (2, 3, 4) ORDER BY id")]
        dd.act2(conn, check)
    assert check.ok
    assert [tuple(r) for r in conn.execute("SELECT * FROM memories WHERE id IN (2, 3, 4) ORDER BY id")] == before
    token, changes = state_token(conn), conn.total_changes
    dependency_impact.find_impacts(conn)
    dependency_impact.assess_memories(conn, [2, 3, 4])
    build_graph(conn)
    assert state_token(conn) == token and conn.total_changes == changes


def test_act2_graph_shows_arrows_and_marks():
    graph = build_graph(act2_state())
    assert dd._dependency_arrows(graph) == {("M5", "M8"), ("M6", "M2"), ("M7", "Server Orion")}
    assert dd._marks(graph) == {"M2", "M3"}


@pytest.mark.parametrize("date", ["2026-03-05", "2026-12-04"])
def test_act3_clears_only_nimbus(date):
    conn, check = act2_state(), dd.Checks(lambda line: None)
    with dd.network_guard():
        dd.act3(conn, check, date)
    assert check.ok, [text for ok, text in check.results if not ok]
    status = dict(conn.execute("SELECT id, status FROM memories").fetchall())
    assert status[2] == "historical" and status[9] == "active"
    reasons = dependency_impact.revalidation_reasons(conn)
    assert sorted(reasons) == [3] and len(reasons[3]) == 2
    assert any("through App Nimbus" in r for r in reasons[3])
    assert any("App Nimbus's Python version (production) changed from 3.11 [M2] to 3.12 [M9]" in r for r in reasons[3])


def test_act3_preview_writes_nothing_until_confirmed():
    conn = act2_state()
    token, changes = state_token(conn), conn.total_changes
    result = dd.preview(conn, *dd.ACT3[1:4], observed_at="2026-03-05", mode="rules")
    assert [(d.decision, d.sub_type) for d in result.decisions] == [("REPLACE", "supersede")]
    assert state_token(conn) == token and conn.total_changes == changes
    dd.commit(conn, result)
    assert state_token(conn) != token


def test_in_memory_run_passes_and_creates_no_files(real, capsys):
    data = config.ROOT / "data"
    listing = {p.name: (p.stat().st_size, p.stat().st_mtime_ns) for p in data.iterdir()}
    assert dd.main([]) == 0
    out = capsys.readouterr().out
    assert "FAIL" not in out and "checks passed" in out
    assert {p.name: (p.stat().st_size, p.stat().st_mtime_ns) for p in data.iterdir()} == listing


# ---------------- no AI, no outbound network ----------------

def test_no_network_and_no_ai(monkeypatch, capsys):
    calls = []
    trap = lambda *args, **kwargs: calls.append(args) or pytest.fail("AI or network was called")  # noqa: E731
    monkeypatch.setattr(config, "GEMINI_API_KEY", "fake-key-for-the-test")
    for module in (llm, extractor, retrieval):
        monkeypatch.setattr(module, "call_gemini", trap)
    monkeypatch.setattr(requests.sessions.Session, "request", trap)
    attempts = len(dd.BLOCKED)
    seen = []
    real_act1 = dd.act1
    monkeypatch.setattr(dd, "act1", lambda conn, check: seen.append(config.GEMINI_API_KEY) or real_act1(conn, check))
    assert dd.run_in_memory(out=lambda line: None) == 0
    assert calls == [] and len(dd.BLOCKED) == attempts
    assert seen == [""], "the key is cleared while the demo runs"
    assert config.GEMINI_API_KEY == "fake-key-for-the-test" and llm.call_gemini is trap   # restored afterwards


def test_guard_blocks_outbound_but_allows_localhost():
    server = socket.socket()
    server.bind(("127.0.0.1", 0))
    server.listen(1)
    originals = (socket.getaddrinfo, socket.socket.connect, requests.sessions.Session.request, extractor.call_gemini)
    try:
        with dd.network_guard():
            assert dd.guard_self_check()
            for blocked in (lambda: socket.create_connection(("192.0.2.1", 80), timeout=1),
                            lambda: socket.getaddrinfo("example.com", 443),
                            lambda: socket.socket(socket.AF_INET6).connect(("2001:db8::1", 80)),
                            lambda: socket.socket(socket.AF_INET, socket.SOCK_DGRAM).sendto(b"x", ("192.0.2.1", 53)),
                            lambda: requests.get("http://localhost:1", timeout=1)):
                with pytest.raises(dd.NetworkBlocked):
                    blocked()
            result = extractor.extract("Server Z uses Python 3.12.", "2026-01-01", [], mode="llm")
            assert result.error and "switched off" in result.error
            client = socket.create_connection(server.getsockname(), timeout=5)    # this computer: allowed
            accepted, _ = server.accept()
            client.sendall(b"ok")
            assert accepted.recv(2) == b"ok"
            client.close()
            accepted.close()
            assert socket.getaddrinfo("localhost", 80) and socket.getaddrinfo(None, 80)
    finally:
        server.close()
    assert (socket.getaddrinfo, socket.socket.connect, requests.sessions.Session.request,
            extractor.call_gemini) == originals


# ---------------- --save ----------------

def test_save_refuses_the_real_database_paths(real, tmp_path):
    for out, sandbox in ((real[0], tmp_path / "a.db"), (tmp_path / "b.db", real[1])):
        lines = []
        assert dd.save(out, sandbox, out=lines.append) == 2
        assert any("your memory or the demo database" in line for line in lines)
    assert sorted(p.name for p in tmp_path.iterdir()) == ["demo.db", "real.db"]
    for default in ("memorymesh.db", "memorymesh_demo.db"):
        assert dd.is_protected(config.ROOT / "data" / default)       # the default names, whatever is configured


@pytest.mark.parametrize("existing", ["out", "sandbox", "out-journal"])
def test_save_refuses_existing_files(real, tmp_path, existing):
    out, sandbox = tmp_path / "dependency_demo.db", tmp_path / "dependency_demo_sandbox.db"
    target = {"out": out, "sandbox": sandbox, "out-journal": tmp_path / "dependency_demo.db-journal"}[existing]
    target.write_bytes(b"precious content")
    lines = []
    assert dd.save(out, sandbox, out=lines.append) == 2
    assert any("already exists" in line for line in lines)
    assert target.read_bytes() == b"precious content"
    assert sorted(p.name for p in tmp_path.iterdir()) == sorted(["demo.db", "real.db", target.name])


def test_save_creates_marked_act2_databases(saved):
    out, sandbox = saved
    assert dd.has_mark(out) and dd.has_mark(sandbox)
    conn = sqlite3.connect(f"{out.as_uri()}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    try:
        assert conn.execute("SELECT COUNT(*) FROM memories").fetchone()[0] == 8
        assert sorted(dependency_impact.revalidation_reasons(conn)) == [2, 3]
    finally:
        conn.close()
    conn = sqlite3.connect(f"{sandbox.as_uri()}?mode=ro", uri=True)
    try:
        assert conn.execute("SELECT COUNT(*) FROM memories").fetchone()[0] == 0
    finally:
        conn.close()


# ---------------- --cleanup ----------------

def test_cleanup_deletes_only_marked_files(saved, real, tmp_path, monkeypatch):
    out, sandbox = saved
    unmarked = tmp_path / "unmarked.db"
    db.connect(unmarked).close()
    text_file = tmp_path / "notes.db"
    text_file.write_bytes(b"not a database")
    protected_copy = tmp_path / "protected.db"
    protected_copy.write_bytes(out.read_bytes())                 # carries the mark ...
    monkeypatch.setattr(config, "DEMO_DB_PATH", protected_copy)  # ... but is configured as the demo database
    keep = {p: fingerprint(p) for p in (unmarked, text_file, protected_copy)}
    lines = []
    assert dd.cleanup([out, unmarked, text_file, protected_copy, tmp_path / "missing.db"], out=lines.append) == 2
    assert not out.exists()
    assert {p: fingerprint(p) for p in keep} == keep
    assert sum("REFUSED" in line for line in lines) == 3 and any("not there" in line for line in lines)
    assert dd.cleanup([sandbox], out=lines.append) == 0 and not sandbox.exists()


# ---------------- the saved state in the app, under the network guard ----------------

def open_app(saved, monkeypatch):
    out, sandbox = saved
    monkeypatch.setattr(config, "DB_PATH", out)
    monkeypatch.setattr(config, "DEMO_DB_PATH", sandbox)
    st.cache_resource.clear()
    return AppTest.from_file(str(config.ROOT / "app.py"), default_timeout=60).run()


def test_saved_database_opens_in_the_app(saved, monkeypatch):
    with dd.network_guard():
        attempts = len(dd.BLOCKED)
        at = open_app(saved, monkeypatch)
        token = state_token(db.connect(saved[0]))
        at.switch_page("app_pages/graph.py").run()
        assert not at.exception
        dot = at.get("graphviz_chart")[0].proto.spec
        assert dot.count("depends on") == 3 and dot.count("Needs revalidation") == 2
        at.switch_page("app_pages/ask.py").run()
        at.text_input[0].set_value("What Python version does App Ledger use in production?").run()
        next(b for b in at.button if b.label == "Ask").click().run()
        assert not at.exception
        assert list(at.dataframe[0].value["Support"]) == ["Needs attention"]
        assert len(dd.BLOCKED) == attempts
    st.cache_resource.clear()
    assert state_token(db.connect(saved[0])) == token, "looking wrote nothing"


def test_add_page_preview_and_confirm_work_under_the_network_guard(saved, monkeypatch):
    with dd.network_guard():
        assert dd.guard_self_check()
        attempts = len(dd.BLOCKED)
        at = open_app(saved, monkeypatch)
        at.switch_page("app_pages/capture.py").run()
        at.text_area[0].set_value(dd.ACT3[1])
        next(t for t in at.text_input if t.label == "Who said it?").set_value("Config Scanner")
        next(s for s in at.selectbox if s.label == "How far to trust them").set_value("verified")
        next(s for s in at.selectbox if s.label == "How to read it").set_value("rules")
        at.date_input[0].set_value(datetime.date(2026, 3, 5))
        at.get("form_submit_button")[0].click().run()
        assert not at.exception
        st.cache_resource.clear()
        assert dependency_impact.revalidation_reasons(db.connect(saved[0])).keys() == {2, 3}, "preview saved nothing"
        at.button(key="capture_confirm").click().run()
        assert not at.exception
        assert len(dd.BLOCKED) == attempts, "nothing tried to reach the network"
    st.cache_resource.clear()
    conn = db.connect(saved[0])
    status = dict(conn.execute("SELECT id, status FROM memories").fetchall())
    assert status[2] == "historical" and status[9] == "active"
    assert sorted(dependency_impact.revalidation_reasons(conn)) == [3]
    conn.close()


# ---------------- the command line and --serve ----------------

def test_command_line_paths_and_arguments(real, tmp_path, monkeypatch, capsys):
    for path in (dd.SAVE_PATH, dd.SANDBOX_PATH):
        assert path.parent == config.ROOT / "data" and path.suffix == ".db"
        assert path.name not in ("memorymesh.db", "memorymesh_demo.db")
    data = config.ROOT / "data"
    listing = sorted(p.name for p in data.iterdir())
    for argv in (["--bogus"], ["--save", "x.db"], ["--save", "--serve"]):
        assert dd.main(argv) == 2
    assert "Usage" in capsys.readouterr().out
    assert sorted(p.name for p in data.iterdir()) == listing
    args = dd.streamlit_args(8765)
    for option, value in (("--server.address", "127.0.0.1"), ("--server.headless", "true"),
                          ("--browser.gatherUsageStats", "false"), ("--server.fileWatcherType", "none")):
        assert args[args.index(option) + 1] == value


def test_serve_refuses_anything_but_the_marked_files(real, tmp_path, monkeypatch):
    monkeypatch.setattr("streamlit.web.cli.main", lambda *a, **k: pytest.fail("the app must not start"))
    environ = dict(os.environ)
    unmarked = tmp_path / "unmarked.db"
    db.connect(unmarked).close()
    for paths in ((tmp_path / "missing.db", unmarked), (unmarked, unmarked), (real[0], real[1])):
        assert dd.serve(*paths, out=lambda line: None) == 2
    assert dict(os.environ) == environ and config.DB_PATH == real[0]


def listener(kind: str, port: int = 0) -> socket.socket:
    """A socket already listening, like an app that was left running."""
    if kind == "ipv4":
        sock = socket.socket()
        sock.bind(("127.0.0.1", port))
    else:
        if not socket.has_ipv6:
            pytest.skip("this computer has no IPv6")
        sock = socket.socket(socket.AF_INET6)
        sock.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 1 if kind == "ipv6" else 0)
        try:
            sock.bind(("::1" if kind == "ipv6" else "::", port))
        except OSError:
            sock.close()
            pytest.skip("IPv6 loopback is not available here")
    sock.listen(5)
    return sock


@pytest.mark.parametrize("kind", ["ipv4", "ipv6", "every-address"])
def test_serve_refuses_when_another_app_already_listens_on_the_port(saved, monkeypatch, kind):
    """Regression: an app left running on every address answered the browser over ::1 instead of --serve."""
    started = []
    monkeypatch.setattr("streamlit.web.cli.main", lambda *a, **k: started.append(1))
    sock = listener(kind)
    port = sock.getsockname()[1]
    environ, paths, lookup = dict(os.environ), (config.DB_PATH, config.DEMO_DB_PATH), socket.getaddrinfo
    lines = []
    try:
        assert dd.listeners(port), "the listener should be detected"
        assert dd.serve(*saved, port=port, out=lines.append) == 2
    finally:
        sock.close()
    assert started == [], "Streamlit must not start"
    assert any(f"already listening on port {port}" in line for line in lines)
    assert dict(os.environ) == environ and (config.DB_PATH, config.DEMO_DB_PATH) == paths
    assert socket.getaddrinfo is lookup, "the network guard was not installed"
    assert dd.listeners(port) == [], "nothing is listening once the old app is gone"


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def test_serve_runs_the_real_app_on_127_0_0_1_with_the_guard_on(saved):
    port = free_port()
    code = ("import importlib.util, sys; spec = importlib.util.spec_from_file_location('dd', sys.argv[1]); "
            "m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m); "
            "sys.exit(m.serve(sys.argv[2], sys.argv[3], int(sys.argv[4])))")
    env = {k: v for k, v in os.environ.items() if k not in ("GEMINI_API_KEY", "MEMORYMESH_DB", "MEMORYMESH_DEMO_DB")}
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    process = subprocess.Popen([sys.executable, "-u", "-c", code, str(config.ROOT / "scripts" / "dependency_demo.py"),
                                str(saved[0]), str(saved[1]), str(port)], cwd=config.ROOT, env=env,
                               stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    try:
        health, deadline = None, time.time() + 90
        while time.time() < deadline and process.poll() is None:
            try:
                health = urllib.request.urlopen(f"http://127.0.0.1:{port}/_stcore/health", timeout=2).read()
                break
            except OSError:
                time.sleep(0.5)
        assert health == b"ok", "the app did not answer on 127.0.0.1"
        page = urllib.request.urlopen(f"http://127.0.0.1:{port}/", timeout=10).read()
        assert b"<html" in page.lower()
    finally:
        process.terminate()
        output = process.communicate(timeout=30)[0]
    assert "self-check passed" in output and "Network URL" not in output and "External URL" not in output
    assert dd.has_mark(saved[0]) and dd.has_mark(saved[1])


# ---------------- extra safety checks (final audit) ----------------

def listing(folder) -> dict:
    """Every file in a folder with its fingerprint, to prove nothing was added, removed or changed."""
    return {p.name: fingerprint(p) for p in Path(folder).iterdir() if p.is_file()}


@pytest.mark.parametrize("failure", ["copy fails", "file appears", "mark lost"])
def test_save_rolls_back_the_first_file_when_the_second_fails(real, tmp_path, monkeypatch, failure):
    out, sandbox = tmp_path / "dependency_demo.db", tmp_path / "dependency_demo_sandbox.db"
    before = listing(tmp_path)
    real_create = dd._create_exclusive

    class BrokenCopy:
        def backup(self, dest):
            raise sqlite3.OperationalError("disk I/O error (simulated)")

    def create(source, target):
        if target == sandbox and failure == "copy fails":
            return real_create(BrokenCopy(), target)       # the file is created, then the copy fails
        if target == sandbox and failure == "file appears":
            target.write_bytes(b"someone else's file")     # appears between the checks and the creation
        return real_create(source, target)

    monkeypatch.setattr(dd, "_create_exclusive", create)
    if failure == "mark lost":
        monkeypatch.setattr(dd, "has_mark", lambda path: Path(path) != sandbox)
    lines = []
    if failure == "copy fails":
        with pytest.raises(sqlite3.OperationalError, match="simulated"):
            dd.save(out, sandbox, out=lines.append)
    elif failure == "mark lost":
        with pytest.raises(RuntimeError, match="did not keep its mark"):
            dd.save(out, sandbox, out=lines.append)
    else:
        assert dd.save(out, sandbox, out=lines.append) == 2
        assert any("appeared while saving" in line for line in lines)
        assert sandbox.read_bytes() == b"someone else's file", "the file that appeared is left untouched"
        before[sandbox.name] = fingerprint(sandbox)
    assert not out.exists(), "the first file was rolled back"
    assert listing(tmp_path) == before


@pytest.mark.parametrize("case, expected", [("missing folder", "does not exist"),
                                            ("not a .db name", "is not a .db file"),
                                            ("same path twice", "two different files")])
def test_save_refuses_bad_output_paths(real, tmp_path, case, expected):
    paths = {"missing folder": (tmp_path / "missing" / "a.db", tmp_path / "b.db"),
             "not a .db name": (tmp_path / "a.sqlite", tmp_path / "b.db"),
             "same path twice": (tmp_path / "a.db", tmp_path / "a.db")}[case]
    before = listing(tmp_path)
    lines = []
    assert dd.save(*paths, out=lines.append) == 2
    assert lines[0].startswith("Refused") and any(expected in line for line in lines)
    assert listing(tmp_path) == before and not (tmp_path / "missing").exists()


@pytest.mark.parametrize("kind", ["symlink", "unmarked"])
def test_cleanup_refuses_a_symlink_or_an_unmarked_file(saved, tmp_path, kind):
    out, _ = saved
    if kind == "symlink":
        target = tmp_path / "link.db"
        try:
            os.symlink(out, target)          # a link to a MARKED file must still be refused
        except (OSError, NotImplementedError):
            pytest.skip("creating a symbolic link needs extra rights on this computer")
    else:
        target = tmp_path / "plain.db"
        db.connect(target).close()
    keep = fingerprint(out), fingerprint(target)
    lines = []
    assert dd.cleanup([target], out=lines.append) == 2
    assert "REFUSED" in lines[0] and "no mark" in lines[0]
    assert os.path.lexists(target) and (fingerprint(out), fingerprint(target)) == keep
    assert target.is_symlink() == (kind == "symlink")


def test_cleanup_reports_a_locked_file_and_leaves_it(saved, monkeypatch):
    out, sandbox = saved
    before = fingerprint(out)
    original_unlink = Path.unlink

    def unlink(self, *args, **kwargs):
        if self == out:
            raise PermissionError(13, "The file is being used by another process (simulated)", str(self))
        return original_unlink(self, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", unlink)
    lines = []
    assert dd.cleanup([out, sandbox], out=lines.append) == 2
    assert any("could not delete" in line and "still running" in line for line in lines)
    assert out.exists() and fingerprint(out) == before
    assert not sandbox.exists(), "the other, unlocked file is still cleaned up"


@pytest.mark.skipif(sys.platform != "win32", reason="only Windows refuses to delete a file that is open")
def test_cleanup_leaves_a_database_the_app_still_has_open(saved):
    out, _ = saved
    before = fingerprint(out)
    conn = sqlite3.connect(f"{out.as_uri()}?mode=ro", uri=True)        # like the app holding it open
    try:
        assert conn.execute("SELECT COUNT(*) FROM memories").fetchone()[0] == 8
        lines = []
        assert dd.cleanup([out], out=lines.append) == 2
        assert any("could not delete" in line for line in lines)
        assert out.exists()
    finally:
        conn.close()
    assert fingerprint(out) == before
    assert dd.cleanup([out], out=lambda line: None) == 0 and not out.exists()   # once closed, it goes


def test_serve_refuses_to_start_when_the_network_self_check_fails(saved, monkeypatch):
    started, guards = [], []
    monkeypatch.setattr("streamlit.web.cli.main", lambda *a, **k: started.append(1))
    monkeypatch.setattr(dd, "guard_self_check", lambda: False)
    real_guard = dd.network_guard

    def tracked_guard():
        guard = real_guard()
        guards.append(guard)
        return guard

    monkeypatch.setattr(dd, "network_guard", tracked_guard)
    for key in ("MEMORYMESH_DB", "MEMORYMESH_DEMO_DB", "GEMINI_API_KEY", "EXTRACTION_MODE"):
        if key in os.environ:                    # serve() changes these; monkeypatch puts them back afterwards
            monkeypatch.setenv(key, os.environ[key])
        else:
            monkeypatch.setenv(key, "unset")     # registers "not set" as the state to restore ...
            monkeypatch.delenv(key)              # ... and removes the variable again
    for name in ("DB_PATH", "DEMO_DB_PATH", "EXTRACTION_MODE", "GEMINI_API_KEY"):
        monkeypatch.setattr(config, name, getattr(config, name))
    files = {p: fingerprint(p) for p in saved}
    lookup = socket.getaddrinfo
    lines = []
    try:
        assert dd.serve(*saved, port=free_port(), out=lines.append) == 1
    finally:
        for guard in guards:                 # serve() leaves its guard on for the app; undo it here
            guard.__exit__(None, None, None)
    assert started == [], "Streamlit must not start"
    assert any("could not be confirmed" in line and "not started" in line for line in lines)
    assert len(guards) == 1 and socket.getaddrinfo is lookup
    assert {p: fingerprint(p) for p in saved} == files
