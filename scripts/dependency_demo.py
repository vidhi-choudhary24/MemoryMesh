"""Show dependency intelligence in an isolated database: an upstream change flags what depends on it.

Usage (from the project folder):
    python scripts/dependency_demo.py              # Acts 1-3 in memory, one PASS/FAIL line per check
    python scripts/dependency_demo.py --save       # save the Act 2 state for the app (two new files in data/)
    python scripts/dependency_demo.py --serve      # open the saved state in the app, outbound network blocked
    python scripts/dependency_demo.py --cleanup    # delete the two files --save created, and nothing else

The story: App Nimbus depends on Server Orion's Python version, and App Ledger depends on App Nimbus's.
Server Orion moves to Python 3.12 in production, so App Nimbus (directly) and App Ledger (through App
Nimbus) are flagged for revalidation. App Atlas depends on Server Orion only in staging and is not
flagged. Nothing is rewritten: the flagged memories keep their values until someone confirms a new one.

Your memory (data/memorymesh.db) and the demo database (data/memorymesh_demo.db) are never opened.
The default run is entirely in memory. --save never overwrites a file and refuses those two paths.
--serve opens only files this script created (they carry its mark), and --cleanup deletes only those.
No AI is used and outbound network access is blocked in every mode.
"""
import contextlib
import ipaddress
import os
import socket
import sqlite3
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import requests  # noqa: E402

from memorymesh import config, db, dependency_impact, extractor, llm, retrieval  # noqa: E402
from memorymesh.graph import build_graph  # noqa: E402
from memorymesh.memory import ingest  # noqa: E402
from memorymesh.preview import commit, preview, state_token  # noqa: E402

SAVE_PATH = ROOT / "data" / "dependency_demo.db"              # the Act 2 state, shown as "My memory"
SANDBOX_PATH = ROOT / "data" / "dependency_demo_sandbox.db"   # empty, shown as "Demo sandbox"
MARK = 0x4D4D4444                     # PRAGMA application_id "MMDD", set on every file this script creates
SQLITE_MAGIC = b"SQLite format 3" + bytes(1)
DISABLED_KEY = "paste-disabled-for-demo"   # llm.is_configured() treats a key starting with 'paste-' as no key
HOST, PORT = "127.0.0.1", 8501        # an explicit IPv4 address: "localhost" can reach another app over ::1
LOOPBACKS = ("127.0.0.1", "::1")      # checked for an app already listening before --serve starts


# ---------------- no AI, no outbound network ----------------

class NetworkBlocked(ConnectionRefusedError):
    """Raised instead of opening a connection to anything other than this computer."""


BLOCKED = []           # every refused attempt, so tests (and the self-check) can see what was tried


def _is_local(host, wildcard_ok: bool = False) -> bool:
    """True for this computer: 'localhost', 127.x.x.x or ::1 (and, for address lookups, 'any address')."""
    if host is None:
        return True
    if isinstance(host, bytes):
        host = host.decode("ascii", "replace")
    host = str(host).strip("[]").split("%")[0].lower()
    if host == "localhost":
        return True
    if host == "":
        return wildcard_ok
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return False                   # any other name would need a DNS lookup: refused
    if ip.version == 6 and ip.ipv4_mapped:
        ip = ip.ipv4_mapped
    return ip.is_loopback or (wildcard_ok and ip.is_unspecified)


def _refuse(what: str, target):
    BLOCKED.append(f"{what} {target!r}")
    raise NetworkBlocked(f"Outbound network access is blocked in the dependency demo ({what} {target!r}).")


def _check_address(what: str, address) -> None:
    if isinstance(address, (str, bytes)):      # a local socket file (AF_UNIX), never the network
        return
    host = address[0] if isinstance(address, tuple) and address else address
    if not _is_local(host):
        _refuse(what, address)


@contextlib.contextmanager
def network_guard():
    """Block AI calls and every outbound connection except to this computer, then restore everything.

    Layers: the Gemini key is cleared and every reference to call_gemini refuses; requests refuses
    every request; name lookups and socket connections are allowed only for localhost/127.x/::1;
    asyncio's connect paths (including the Windows proactor) are checked too. Listening for the
    browser on localhost is not affected: that is an incoming connection.
    """
    import asyncio.proactor_events
    import asyncio.selector_events

    def no_ai(*args, **kwargs):
        BLOCKED.append("call_gemini")
        raise llm.LLMError("AI is switched off in the dependency demo.")

    def no_requests(self, method, url, *args, **kwargs):
        _refuse("HTTP request", f"{method} {url}")

    def wrap(original, what, position):
        def guarded(*args, **kwargs):
            if position == -1 and len(args) >= 3:         # sendto(data, address) / sendto(data, flags, address)
                _check_address(what, args[-1])
            elif 0 < position < len(args):
                _check_address(what, args[position])
            return original(*args, **kwargs)
        return guarded

    original_getaddrinfo = socket.getaddrinfo

    def getaddrinfo(host, *args, **kwargs):
        if not _is_local(host, wildcard_ok=True):
            _refuse("name lookup", host)
        return original_getaddrinfo(host, *args, **kwargs)

    patches = [(config, "GEMINI_API_KEY", ""),
               (llm, "call_gemini", no_ai), (extractor, "call_gemini", no_ai), (retrieval, "call_gemini", no_ai),
               (requests.sessions.Session, "request", no_requests),
               (socket, "getaddrinfo", getaddrinfo),
               (socket.socket, "connect", wrap(socket.socket.connect, "connect", 1)),
               (socket.socket, "connect_ex", wrap(socket.socket.connect_ex, "connect", 1)),
               (socket.socket, "sendto", wrap(socket.socket.sendto, "send", -1)),
               (asyncio.selector_events.BaseSelectorEventLoop, "sock_connect",
                wrap(asyncio.selector_events.BaseSelectorEventLoop.sock_connect, "connect", 2)),
               (asyncio.proactor_events.BaseProactorEventLoop, "sock_connect",
                wrap(asyncio.proactor_events.BaseProactorEventLoop.sock_connect, "connect", 2))]
    if sys.platform == "win32":
        import asyncio.windows_events
        proactor = asyncio.windows_events.IocpProactor
        patches.append((proactor, "connect", wrap(proactor.connect, "connect", 2)))
    saved = [(target, name, getattr(target, name)) for target, name, _ in patches]
    try:
        for target, name, value in patches:
            setattr(target, name, value)
        yield
    finally:
        for target, name, value in reversed(saved):
            setattr(target, name, value)


def guard_self_check() -> bool:
    """Prove the guard is active: a connection to a documentation-only address (192.0.2.1) must be
    refused by the guard itself, before anything is sent."""
    before = len(BLOCKED)
    try:
        socket.create_connection(("192.0.2.1", 80), timeout=1).close()
    except NetworkBlocked:
        return len(BLOCKED) > before
    except OSError:
        return False                   # refused by something else: the guard is not in place
    return False


# ---------------- the scenario ----------------

# The story, its expectations and the three acts live in memorymesh/dependency_scenario.py, so the app
# can load the same scenario. They are imported under their old names: this script and its tests use them.
from memorymesh.dependency_scenario import (  # noqa: E402,F401
    ACT3, DEPENDENCIES, EXPECTED, NOTES, UPSTREAM_CHANGE, Checks, _check_outcome, _dependency_arrows, _marks,
    act1, act2, act3)


# ---------------- mode 1: everything in memory ----------------

def run_in_memory(out=print, act3_date: str = ACT3[4]) -> int:
    """Play Acts 1-3 in a database that lives only in memory. Returns 0 if every check passed, else 1."""
    check, attempts = Checks(out), len(BLOCKED)
    with network_guard():
        conn = db.connect(":memory:")
        try:
            out("Act 1 - what memory knows in January")
            act1(conn, check)
            out("Act 2 - Server Orion moves to Python 3.12 in production")
            act2(conn, check)
            for memory_id, reasons in sorted(dependency_impact.revalidation_reasons(conn).items()):
                out(f"    M{memory_id}: {reasons[0]}")
            out("Act 3 - App Nimbus is checked and moves to Python 3.12 too (what you do live in the app)")
            act3(conn, check, act3_date)
        finally:
            conn.close()
    check(len(BLOCKED) == attempts, "no AI call and no outbound connection was attempted")
    passed = sum(ok for ok, _ in check.results)
    out(f"{passed}/{len(check.results)} checks passed. Nothing was saved: the database lived only in memory.")
    return 0 if check.ok else 1


# ---------------- file safety ----------------

SIDE_FILES = ("-journal", "-wal", "-shm")


def _show(path) -> str:
    path = Path(path)
    with contextlib.suppress(ValueError):
        return path.resolve().relative_to(ROOT).as_posix()
    return str(path)


def _same(a, b) -> bool:
    if str(a) == ":memory:" or str(b) == ":memory:":
        return False
    if os.path.normcase(os.path.abspath(str(a))) == os.path.normcase(os.path.abspath(str(b))):
        return True
    with contextlib.suppress(OSError):
        return os.path.samefile(a, b)
    return False


def is_protected(path) -> bool:
    """Your memory or the demo database, as configured or by their default names."""
    protected = (config.DB_PATH, config.DEMO_DB_PATH, ROOT / "data" / "memorymesh.db", ROOT / "data" / "memorymesh_demo.db")
    return any(_same(path, p) for p in protected)


def has_mark(path) -> bool:
    """True only for an SQLite file whose header carries this script's mark. Reads 72 bytes, opens nothing."""
    try:
        with open(path, "rb") as f:
            header = f.read(72)
    except OSError:
        return False
    return len(header) == 72 and header[:16] == SQLITE_MAGIC and int.from_bytes(header[68:72], "big") == MARK


def _create_exclusive(source, target: Path) -> None:
    """Create target (refused by the operating system if it already exists) and copy source into it."""
    fd = os.open(target, os.O_CREAT | os.O_EXCL | os.O_WRONLY | getattr(os, "O_BINARY", 0))
    os.close(fd)
    try:                                         # the file is ours from here on: O_EXCL guarantees it is new
        dest = sqlite3.connect(str(target))
        try:
            source.backup(dest)
        finally:
            dest.close()
    except BaseException:
        with contextlib.suppress(OSError):
            os.remove(target)
        raise


def _refused(out, problems) -> int:
    out("Refused. Nothing was created, opened or changed:")
    for problem in problems:
        out(f"  - {problem}")
    return 2


# ---------------- mode 2: save the Act 2 state ----------------

def save(out_path=SAVE_PATH, sandbox_path=SANDBOX_PATH, out=print) -> int:
    """Write the Act 2 state and an empty sandbox to two NEW files, both marked. 0 saved, 1 failed, 2 refused."""
    out_path, sandbox_path = Path(out_path), Path(sandbox_path)
    problems = []
    for path in (out_path, sandbox_path):
        if is_protected(path):
            problems.append(f"{_show(path)} is your memory or the demo database")
        if path.suffix != ".db":
            problems.append(f"{_show(path)} is not a .db file")
        if not path.parent.is_dir():
            problems.append(f"the folder {_show(path.parent)} does not exist")
        for candidate in [path] + [Path(str(path) + side) for side in SIDE_FILES]:
            if os.path.lexists(candidate):
                problems.append(f"{_show(candidate)} already exists (nothing is ever overwritten; "
                                "run --cleanup first, or move it away yourself)")
    if _same(out_path, sandbox_path):
        problems.append("the saved state and the sandbox must be two different files")
    if problems:
        return _refused(out, problems)

    check, created = Checks(lambda line: None), []
    with network_guard():
        state, empty = db.connect(":memory:"), db.connect(":memory:")
        try:
            act1(state, check)
            act2(state, check)
            if not check.ok:
                out("The Act 2 state did not come out as expected, so nothing was created:")
                for line in [text for ok, text in check.results if not ok]:
                    out(f"  FAIL  {line}")
                return 1
            try:
                for source, target in ((state, out_path), (empty, sandbox_path)):
                    source.execute(f"PRAGMA application_id = {MARK}")
                    _create_exclusive(source, target)
                    created.append(target)
                    if not has_mark(target):
                        raise RuntimeError(f"{_show(target)} did not keep its mark")
            except BaseException as exc:
                for path in created:                  # only files this call created
                    with contextlib.suppress(OSError):
                        os.remove(path)
                if isinstance(exc, FileExistsError):
                    return _refused(out, [f"{_show(exc.filename)} appeared while saving; it was left untouched"])
                raise
        finally:
            state.close()
            empty.close()
    out("Saved the Act 2 state (8 memories; M2 and M3 need revalidation) to two new files:")
    out(f"  {_show(out_path):<34} shown in the app as 'My memory'")
    out(f"  {_show(sandbox_path):<34} shown as 'Demo sandbox' (empty)")
    out("Next: python scripts/dependency_demo.py --serve")
    out("When you are finished: python scripts/dependency_demo.py --cleanup")
    return 0


# ---------------- mode 3: delete only what --save created ----------------

def cleanup(paths=(SAVE_PATH, SANDBOX_PATH), out=print) -> int:
    """Delete each path only if it carries this script's mark. 0 done, 2 if anything was refused."""
    refused = False
    for path in map(Path, paths):
        if not os.path.lexists(path):
            out(f"  {_show(path)}: not there, nothing to do")
        elif is_protected(path):
            out(f"  {_show(path)}: REFUSED, this is your memory or the demo database")
            refused = True
        elif path.is_symlink() or not path.is_file() or not has_mark(path):
            out(f"  {_show(path)}: REFUSED, not a file created by this script (no mark); left untouched")
            refused = True
        else:
            try:
                path.unlink()
                out(f"  {_show(path)}: deleted")
            except OSError as exc:
                out(f"  {_show(path)}: could not delete ({exc.strerror}); is the app still running?")
                refused = True
        for side in SIDE_FILES:
            if os.path.lexists(str(path) + side):
                out(f"  {_show(str(path) + side)}: left untouched (only marked databases are deleted)")
    return 2 if refused else 0


# ---------------- mode 4: open the saved state in the app, network blocked ----------------

LIVE_STEPS = """Act 3, live in the app (the browser talks to this computer only):
  1. Open Add something to remember.
  2. Text: App Nimbus migrated to Python 3.12 in production.
     Who said it: Config Scanner   Trust: verified   How to read it: rules
  3. Click See what will change: it should propose REPLACE / supersede. Then click Confirm and save.
  4. Connections: M2 is now a past value with no mark, M6 points to the new M9, M3 is still marked.
     Ask: What Python version does App Ledger use in production? -> Needs attention, with two reasons.
Stop the app with Ctrl+C. Then: python scripts/dependency_demo.py --cleanup"""


def listeners(port: int = PORT) -> list:
    """The loopback addresses where something already accepts connections on this port.

    Windows lets a new app bind 127.0.0.1 while an older app holds the same port on every address, and a
    browser asked for "localhost" may then reach the older app over ::1. So both addresses are checked.
    An address that refuses, or that this computer does not support (no IPv6), counts as free.
    """
    busy = []
    for address in LOOPBACKS:
        try:
            socket.create_connection((address, port), timeout=1).close()
        except OSError:
            continue
        busy.append(address)
    return busy


def streamlit_args(port: int = PORT) -> list:
    """Listen on 127.0.0.1 only; no usage statistics, no IP lookups, no module reloading."""
    return ["streamlit", "run", str(ROOT / "app.py"),
            "--server.address", HOST, "--server.port", str(port), "--server.headless", "true",
            "--browser.gatherUsageStats", "false", "--server.fileWatcherType", "none", "--server.runOnSave", "false"]


def serve(db_path=SAVE_PATH, sandbox_path=SANDBOX_PATH, port: int = PORT, out=print) -> int:
    """Start the app on the two marked files, with AI off and outbound network blocked in this process."""
    problems = []
    for path in map(Path, (db_path, sandbox_path)):
        if is_protected(path):
            problems.append(f"{_show(path)} is your memory or the demo database")
        elif not path.is_file():
            problems.append(f"{_show(path)} does not exist: run python scripts/dependency_demo.py --save first")
        elif not has_mark(path):
            problems.append(f"{_show(path)} was not created by this script (no mark), so it is not opened")
    if _same(db_path, sandbox_path):
        problems.append("the saved state and the sandbox must be two different files")
    if not problems:
        busy = listeners(port)
        if busy:
            problems.append(f"another app is already listening on port {port} ({', '.join(busy)}). Stop it first "
                            "(Ctrl+C in its window), then run --serve again")
    if problems:
        return _refused(out, problems)

    # Point the app at the two marked files only. Variables set here win over .env (load_dotenv never
    # overrides), and they disappear when this process ends: nothing is left behind in your terminal.
    os.environ.update({"MEMORYMESH_DB": str(db_path), "MEMORYMESH_DEMO_DB": str(sandbox_path),
                       "GEMINI_API_KEY": DISABLED_KEY, "EXTRACTION_MODE": "rules"})
    config.DB_PATH, config.DEMO_DB_PATH, config.EXTRACTION_MODE = Path(db_path), Path(sandbox_path), "rules"
    guard = network_guard()
    guard.__enter__()                              # stays on until the app stops
    if not guard_self_check():
        out("The network guard could not be confirmed, so the app was not started.")
        return 1
    out(f"Showing {_show(db_path)} as 'My memory' and {_show(sandbox_path)} as 'Demo sandbox'.")
    out("AI is off and outbound network access is blocked (self-check passed); only this computer is allowed.")
    out(f"Open http://{HOST}:{port} in your browser.")
    out(LIVE_STEPS)
    os.chdir(ROOT)                                 # so the app's theme (.streamlit/config.toml) is used
    from streamlit.web import cli as streamlit_cli
    sys.argv = streamlit_args(port)
    return streamlit_cli.main()


def main(argv=None) -> int:
    argv = sys.argv[1:] if argv is None else list(argv)
    with contextlib.suppress(AttributeError, ValueError):
        sys.stdout.reconfigure(errors="replace")   # a console that cannot show an arrow still shows the rest
    modes = {(): run_in_memory, ("--save",): save, ("--serve",): serve, ("--cleanup",): cleanup}
    if tuple(argv) not in modes:
        print(__doc__.split("The story")[0].strip())
        return 2
    return modes[tuple(argv)]()


if __name__ == "__main__":
    sys.exit(main())
