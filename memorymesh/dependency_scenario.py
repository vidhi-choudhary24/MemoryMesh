"""The dependency-intelligence scenario: its data, its three acts, and a safe way to load it.

The story: App Nimbus depends on Server Orion's Python version, and App Ledger depends on App Nimbus's.
Server Orion moves to Python 3.12 in production, so App Nimbus (directly) and App Ledger (through App
Nimbus) are flagged for revalidation. App Atlas depends on Server Orion only in staging and is not
flagged. Nothing is rewritten: the flagged memories keep their values until someone confirms a new one.

  * act1, act2, act3 play the story into a connection and record one PASS/FAIL per expectation in a
    Checks object. scripts/dependency_demo.py uses them for its self-check and for --save.
  * load(conn) puts the Act 2 state into an EMPTY database that is not one of the protected files.
    It builds and checks that state in memory first, then copies it in one locked transaction, so
    nothing is written unless every check passed, and a failure leaves the target unchanged. It never
    deletes or overwrites existing memories: a database with any row in it is refused. See the notes
    above load() for exactly what is and is not protected.

No AI is used: notes are read by the rule-based extractor and dependencies are stored as structured
claims. Nothing here opens a network connection.
"""
import os
import sqlite3
from dataclasses import dataclass, field

from . import config, db, dependency_impact
from .graph import build_graph
from .memory import ingest
from .preview import commit, preview, state_token

# PRAGMA application_id "MMDD": scripts/dependency_demo.py marks every file it creates with it
DEMO_FILE_MARK = 0x4D4D4444

# ---------------- the scenario ----------------

NOTES = [   # read by the rule-based extractor: (memory, text, source, trust, received on)
    ("M1", "Server Orion uses Python 3.11 in production.", "Ops Wiki", "verified", "2026-01-05"),
    ("M2", "App Nimbus uses Python 3.11 in production.", "Ops Wiki", "verified", "2026-01-06"),
    ("M3", "App Ledger uses Python 3.11 in production.", "Ops Wiki", "verified", "2026-01-06"),
    ("M4", "App Atlas uses Python 3.11 in staging.", "Ops Wiki", "verified", "2026-01-06"),
]
DEPENDENCIES = [   # stored as structured claims: (memory, dependent, upstream, scope)
    ("M5", "App Nimbus", "Server Orion", None),
    ("M6", "App Ledger", "App Nimbus", None),
    ("M7", "App Atlas", "Server Orion", "staging"),
]
UPSTREAM_CHANGE = ("M8", "On 2026-03-01, Server Orion migrated to Python 3.12 in production.",
                   "SRE Lead", "normal", "2026-03-02")
ACT3 = ("M9", "App Nimbus migrated to Python 3.12 in production.", "Config Scanner", "verified", "2026-03-05")
EXPECTED = {"M1": "COEXIST/new_fact", "M2": "COEXIST/different_entity", "M3": "COEXIST/different_entity",
            "M4": "COEXIST/different_entity", "M5": "COEXIST/new_fact", "M6": "COEXIST/different_entity",
            "M7": "COEXIST/different_entity", "M8": "REPLACE/supersede", "M9": "REPLACE/supersede"}


class Checks:
    """Collects one PASS/FAIL line per expectation and prints it as it goes."""

    def __init__(self, out=print):
        self.results, self.out = [], out

    def __call__(self, passed, text: str) -> bool:
        self.results.append((bool(passed), text))
        self.out(f"  {'PASS' if passed else 'FAIL'}  {text}")
        return bool(passed)

    @property
    def ok(self) -> bool:
        return bool(self.results) and all(passed for passed, _ in self.results)


def _check_outcome(check, key, report, text):
    if report.error or not report.outcomes:
        return check(False, f"{key}: nothing stored ({report.error})")
    o = report.outcomes[0]
    got = f"{o.decision.decision}/{o.decision.sub_type}"
    return check(f"M{o.memory_id}" == key and got == EXPECTED[key],
                 f"M{o.memory_id} {got:<25} {text}  (expected {key} {EXPECTED[key]})")


def _dependency_arrows(graph) -> set:
    """(dependency memory, what it points at) for every 'depends on' arrow; entity boxes by name."""
    return {(a, b if graph.nodes[b].get("kind") != "entity" else graph.nodes[b]["label"])
            for a, b, d in graph.edges(data=True) if d.get("kind") == "depends_on"}


def _marks(graph) -> set:
    return {n for n, d in graph.nodes(data=True) if d.get("revalidate")}


def act1(conn, check) -> None:
    """What memory knows in January: four Python versions and three dependencies. Nothing is flagged."""
    for key, text, source, trust, date in NOTES:
        _check_outcome(check, key, ingest(conn, text, source, trust, date, mode="rules"), text)
    for key, dependent, upstream, scope in DEPENDENCIES:
        claim = {"entity": dependent, "attribute": "depends_on_python_version", "value": upstream, "scope": scope}
        report = ingest(conn, f"{dependent} relies on {upstream}'s Python version.", "Platform Team", "verified",
                        "2026-01-07", mode="demo", demo_claims=[claim])
        _check_outcome(check, key, report, f"[structured] {dependent} depends on {upstream}'s Python version "
                                           f"({scope or 'general'})")
    check(not dependency_impact.revalidation_reasons(conn), "no memory needs revalidation yet")


def act2(conn, check) -> None:
    """Server Orion moves to Python 3.12 in production: M2 and M3 are flagged, M4 is not, nothing is rewritten."""
    watched = "SELECT id, value, status, valid_from, valid_to FROM memories WHERE id IN (2, 3, 4) ORDER BY id"
    before = [tuple(r) for r in conn.execute(watched)]
    key, text, source, trust, date = UPSTREAM_CHANGE
    _check_outcome(check, key, ingest(conn, text, source, trust, date, mode="rules"), text)

    token, changes = state_token(conn), conn.total_changes
    reasons = dependency_impact.revalidation_reasons(conn)
    labels = {m: a.label for m, a in dependency_impact.assess_memories(conn, [2, 3, 4]).items()}
    graph = build_graph(conn)
    check(sorted(reasons) == [2, 3], f"flagged for revalidation: {', '.join(f'M{m}' for m in sorted(reasons))} "
                                     "(expected M2 and M3)")
    direct, multi_hop = (reasons.get(2) or [""])[0], (reasons.get(3) or [""])[0]
    check("App Nimbus depends on Server Orion" in direct and "[M5]" in direct,
          "M2 (App Nimbus) is flagged directly, through dependency M5")
    check("through App Nimbus" in multi_hop and "M6, M5" in multi_hop,
          "M3 (App Ledger) is flagged through App Nimbus, through dependencies M6 and M5")
    check(4 not in reasons, "M4 (App Atlas, staging) is not flagged: its dependency is staging-only")
    check(labels == {2: "needs_attention", 3: "needs_attention", 4: "supported"},
          f"support labels: M2 {labels.get(2)}, M3 {labels.get(3)}, M4 {labels.get(4)}")
    check([tuple(r) for r in conn.execute(watched)] == before,
          "M2, M3 and M4 keep their values, status and dates: flagged, not rewritten")
    check(_dependency_arrows(graph) == {("M5", "M8"), ("M6", "M2"), ("M7", "Server Orion")},
          "graph: M5 -> M8 (Orion's 3.12), M6 -> M2, M7 -> the Server Orion box (no staging value)")
    check(_marks(graph) == {"M2", "M3"}, "graph: M2 and M3 are marked 'Needs revalidation'")
    check(state_token(conn) == token and conn.total_changes == changes,
          "finding the flags, the labels and the graph wrote nothing")


def act3(conn, check, date: str = ACT3[4]) -> None:
    """App Nimbus moves to 3.12 too, through the Add page's preview and confirm: only M2's flag clears."""
    key, text, source, trust, _ = ACT3
    token = state_token(conn)
    result = preview(conn, text, source, trust, observed_at=date, mode="rules")
    proposed = [f"{d.decision}/{d.sub_type}" for d in result.decisions]
    check(proposed == [EXPECTED[key]] and state_token(conn) == token,
          f"preview proposes {', '.join(proposed) or 'nothing'} and saves nothing")
    _check_outcome(check, key, commit(conn, result), text)

    reasons = dependency_impact.revalidation_reasons(conn)
    status = dict(conn.execute("SELECT id, status FROM memories WHERE id IN (2, 9)").fetchall())
    graph = build_graph(conn)
    check(status.get(2) == "historical" and 2 not in reasons,
          "M2 (3.11) is now a past value, so its flag is gone; M9 (3.12) is current")
    check(9 not in reasons, "M9 is not flagged: it was recorded after Server Orion's change")
    check(sorted(reasons) == [3] and len(reasons[3]) == 2,
          f"M3 (App Ledger) is still flagged, now with {len(reasons.get(3, []))} reasons "
          "(Orion through App Nimbus, and App Nimbus's own change)")
    check(4 not in reasons, "M4 (App Atlas, staging) is still not flagged")
    check(("M6", "M9") in _dependency_arrows(graph) and _marks(graph) == {"M3"},
          "graph: M6 now points to M9, and only M3 is marked")


# ---------------- loading the Act 2 state into a workspace ----------------
#
# What is protected, and how:
#   * Which file: the target's main database file is compared with every protected file by file
#     identity (os.path.samefile: volume and file number), so \\?\ paths, hard links, 8.3 short names,
#     symbolic links and \\localhost\C$ share aliases of a protected file are recognised. When either file
#     does not exist, the normalised absolute paths are compared instead. When identity cannot be
#     established (an error other than "not found"), the target is treated as protected: refused.
#   * Which database: only the connection's "main" database is ever written. Attached databases and
#     the temp database are neither checked nor written.
#   * Files made by scripts/dependency_demo.py carry a mark and are refused wherever they are.
#   * Nothing is overwritten: the target must hold no rows at all, in any table.
#   * Atomic and race-free between connections: the rows are copied in ONE transaction started with
#     BEGIN IMMEDIATE, which takes SQLite's write lock first; emptiness is checked again under that lock,
#     so another connection or process cannot add rows between the check and the copy. Any failure rolls
#     the whole transaction back.
#   * Not covered: other code using the SAME connection object from another thread while load() runs.
#     SQLite cannot tell those statements apart from load()'s own. Callers that share one connection
#     between threads (the Streamlit app does) must serialise access themselves.

class UnsafeScenarioTarget(Exception):
    """Raised, before anything is written, when load() is pointed at a database it must not change."""


@dataclass
class LoadResult:
    checks: list = field(default_factory=list)     # (passed, text) for every Act 1 and Act 2 expectation
    memories: int = 0
    flagged: list = field(default_factory=list)    # memory ids that need revalidation after loading


def protected_paths() -> list:
    """Files load() never writes to: your memory, the demo database (as configured and by their default
    names) and the two files scripts/dependency_demo.py --save creates."""
    data = config.ROOT / "data"
    return [config.DB_PATH, config.DEMO_DB_PATH, data / "memorymesh.db", data / "memorymesh_demo.db",
            data / "dependency_demo.db", data / "dependency_demo_sandbox.db"]


def _exists(path) -> bool:
    """True if path exists, False if it does not. Any other error (no permission, bad path) is raised:
    the caller then cannot tell which file this is, and refuses."""
    try:
        os.stat(path)
    except (FileNotFoundError, NotADirectoryError):
        return False
    return True


def _normalised(path) -> str:
    return os.path.normcase(os.path.abspath(str(path)))


def _same_file(a, b) -> bool:
    """True if a and b are the same file: by file identity when both exist, else by normalised path.
    Raises OSError when that cannot be established."""
    if _exists(a) and _exists(b):
        return os.path.samefile(a, b)
    return _normalised(a) == _normalised(b)


def _tuples(conn, sql: str) -> list:
    """Run a read-only statement and return plain tuples, whatever row factory the connection uses."""
    cursor = conn.cursor()
    cursor.row_factory = None
    try:
        return cursor.execute(sql).fetchall()
    finally:
        cursor.close()


def _main_file(conn) -> str:
    """The file behind the connection's main database ('' for an in-memory or temporary one).
    PRAGMA database_list is read by column position: (seq, name, file)."""
    mains = [row for row in _tuples(conn, "PRAGMA database_list") if row[1] == "main"]
    if len(mains) != 1:
        raise UnsafeScenarioTarget("Refusing to load the dependency scenario: the connection's main database "
                                   "could not be identified.")
    return mains[0][2] or ""


def _row_counts(conn) -> dict:
    tables = [r[0] for r in _tuples(
        conn, "SELECT name FROM main.sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%' ORDER BY name")]
    return {t: _tuples(conn, f'SELECT COUNT(*) FROM main."{t}"')[0][0] for t in tables}


def _columns(conn) -> dict:
    """{table: [column, ...]} of the main database, for comparing the target with the scenario."""
    tables = [r[0] for r in _tuples(
        conn, "SELECT name FROM main.sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%' ORDER BY rowid")]
    return {t: [c[1] for c in _tuples(conn, f'PRAGMA main.table_info("{t}")')] for t in tables}


def _refuse_unless_empty(conn) -> None:
    used = {table: n for table, n in _row_counts(conn).items() if n}
    if used:
        detail = ", ".join(f"{table} {n}" for table, n in sorted(used.items()))
        raise UnsafeScenarioTarget("Refusing to load the dependency scenario: this database is not empty "
                                   f"({detail}). Nothing was deleted; clear it yourself first if you want "
                                   "the scenario here.")


def check_safe_target(conn) -> None:
    """Refuse (UnsafeScenarioTarget) unless conn is an in-memory database or a file that is not protected,
    was not created by dependency_demo.py, is not in a transaction, and holds no rows at all."""
    if not isinstance(conn, sqlite3.Connection):
        raise UnsafeScenarioTarget("Refusing to load the dependency scenario: not an SQLite connection.")
    path = _main_file(conn)
    if path:
        for protected in protected_paths():
            try:
                same = _same_file(path, protected)
            except (OSError, ValueError) as exc:
                raise UnsafeScenarioTarget(f"Refusing to load the dependency scenario into {path}: it could not "
                                           f"be told apart from the protected database {protected} ({exc}).")
            if same:
                raise UnsafeScenarioTarget(f"Refusing to load the dependency scenario into {path}: it is a "
                                           "protected database (your memory, the demo database or a "
                                           "dependency_demo.py file).")
        if _tuples(conn, "PRAGMA main.application_id")[0][0] == DEMO_FILE_MARK:
            raise UnsafeScenarioTarget(f"Refusing to load the dependency scenario into {path}: it was created by "
                                       "scripts/dependency_demo.py, which manages that file itself.")
    if conn.in_transaction:
        raise UnsafeScenarioTarget("Refusing to load the dependency scenario: the database has unsaved changes "
                                   "in progress.")
    _refuse_unless_empty(conn)


def _snapshot(staging) -> list:
    """[(table, columns, rows)] of the scenario database, tables in creation order."""
    return [(table, columns, _tuples(staging, f'SELECT {", ".join(chr(34) + c + chr(34) for c in columns)} '
                                              f'FROM main."{table}" ORDER BY rowid'))
            for table, columns in _columns(staging).items()]


def load(conn) -> LoadResult:
    """Put the Act 2 state (8 memories; M2 and M3 need revalidation) into an empty, unprotected database.

    The state is built and checked in a private in-memory database first. Only if every check passes are
    its rows copied into the main database of conn, in one transaction that holds SQLite's write lock and
    re-checks that the target is still empty. Nothing existing is ever deleted or overwritten. Raises
    UnsafeScenarioTarget if refused; RuntimeError if the scenario did not come out as expected;
    sqlite3.Error if the copy fails. In every one of those cases conn's database is unchanged."""
    check_safe_target(conn)
    check = Checks(lambda line: None)
    staging = db.connect(":memory:")
    try:
        act1(staging, check)
        act2(staging, check)
        if not check.ok:
            failed = "; ".join(text for ok, text in check.results if not ok)
            raise RuntimeError(f"The dependency scenario did not come out as expected, so nothing was loaded: "
                               f"{failed}")
        if _columns(conn) != _columns(staging) or \
                _tuples(conn, "PRAGMA main.user_version") != _tuples(staging, "PRAGMA main.user_version"):
            raise UnsafeScenarioTarget("Refusing to load the dependency scenario: this database's tables or "
                                       "schema version differ from this software's. Nothing was written.")
        rows = _snapshot(staging)
        # Worked out on the scenario copy, which holds exactly what is copied: nothing reads the target
        # after COMMIT, so nothing can fail once the rows are in.
        memories = _tuples(staging, "SELECT COUNT(*) FROM main.memories")[0][0]
        flagged = sorted(dependency_impact.revalidation_reasons(staging))
    finally:
        staging.close()

    check_safe_target(conn)                          # again, just before taking the lock
    conn.execute("BEGIN IMMEDIATE")                  # the write lock: no other connection can write now
    try:
        _refuse_unless_empty(conn)                   # still empty, now that nobody else can add rows
        conn.execute("PRAGMA defer_foreign_keys = ON")    # checked at COMMIT, once every table is filled
        for table, columns, data in rows:
            if data:
                names = ", ".join(f'"{c}"' for c in columns)
                marks = ", ".join("?" for _ in columns)
                conn.executemany(f'INSERT INTO main."{table}" ({names}) VALUES ({marks})', data)
        conn.execute("COMMIT")                       # SQL, not conn.commit(): that does nothing in autocommit mode
    except BaseException:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        raise
    return LoadResult(checks=list(check.results), memories=memories, flagged=flagged)
