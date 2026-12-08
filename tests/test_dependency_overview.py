"""The Dependency overview (Stage 4A): exact numbers, relevant changes and affected memories, read-only.

In-memory databases for the module; temporary files for the page (AppTest). Upstream facts go through the
rule-based extractor; dependency records are saved structured claims, as in test_dependency_impact.
No AI, no network; data/ is never opened.
"""
import hashlib
import sqlite3
import time

import pytest
import streamlit as st
from streamlit.testing.v1 import AppTest

from memorymesh import config, db, dependency_impact, dependency_scenario as scenario
from memorymesh.dependency_overview import affected_by_subject, relevant_changes, summary
from memorymesh.memory import ingest
from ui import state

APP = config.ROOT / "app.py"
ATTR = {"python": "depends_on_python_version", "db": "depends_on_database_host"}


@pytest.fixture
def conn():
    c = db.connect(":memory:")
    yield c
    c.close()


def note(conn, text, date, source="Ops Wiki", trust="verified"):
    report = ingest(conn, text, source, trust, date, mode="rules")
    assert report.error is None and report.outcomes, (text, report.error)
    return report.outcomes[0].memory_id


def depend(conn, entity, upstream, date, scope=None, kind="python"):
    report = ingest(conn, f"{entity} depends on {upstream}.", "Ops Wiki", "verified", date, mode="demo",
                    demo_claims=[{"entity": entity, "attribute": ATTR[kind], "value": upstream, "scope": scope}])
    assert report.error is None and report.outcomes, report.error
    return report.outcomes[0].memory_id


def acts(conn, upto: int) -> None:
    check = scenario.Checks(lambda line: None)
    for act in (scenario.act1, scenario.act2, scenario.act3)[:upto]:
        act(conn, check)
    assert upto == 0 or check.ok, [text for ok, text in check.results if not ok]


def active(conn) -> int:
    return conn.execute("SELECT COUNT(*) FROM memories WHERE status = 'active'").fetchone()[0]


def everything(conn) -> str:
    """Every row of every table, schema included: any write would change it."""
    return hashlib.sha256("\n".join(conn.iterdump()).encode("utf-8")).hexdigest()


def shape(s) -> dict:
    return {"active": s.active_memories, "links": s.dependency_links, "upstream": s.upstream_subjects,
            "downstream": s.downstream_subjects, "revalidate": s.needs_revalidation, "ignored": len(s.ignored),
            "changes": [c.change.memory_id for c in s.changes],
            "affected": [(a.entity, [(m.memory_id, m.hops, len(m.reasons)) for m in a.memories]) for a in s.affected]}


# ---------------- the scenario, act by act ----------------

def test_an_empty_database(conn):
    s = summary(conn)
    assert s.is_empty and not s.has_links
    assert shape(s) == {"active": 0, "links": 0, "upstream": [], "downstream": [], "revalidate": 0, "ignored": 0,
                        "changes": [], "affected": []}


def test_act1_three_links_and_nothing_to_revalidate(conn):
    acts(conn, 1)
    s = summary(conn)
    assert shape(s) == {"active": 7, "links": 3, "upstream": ["App Nimbus", "Server Orion"],
                        "downstream": ["App Atlas", "App Ledger", "App Nimbus"], "revalidate": 0, "ignored": 0,
                        "changes": [], "affected": []}
    assert s.active_memories == active(conn) and not s.is_empty and s.has_links


def test_act2_orion_changes_and_two_memories_need_revalidation(conn):
    acts(conn, 2)
    s = summary(conn)
    assert shape(s) == {"active": 7, "links": 3, "upstream": ["App Nimbus", "Server Orion"],
                        "downstream": ["App Atlas", "App Ledger", "App Nimbus"], "revalidate": 2, "ignored": 0,
                        "changes": [1],
                        "affected": [("App Nimbus", [(2, 1, 1)]), ("App Ledger", [(3, 2, 1)])]}
    change = s.changes[0]
    assert change.change.describe().startswith("Server Orion's Python version (production) changed from 3.11 [M1]")
    assert [e.memory_id for e in change.watched_by] == [5]      # M7 (App Atlas) is staging-only: not watching
    assert change.dependents == ["App Nimbus"] and change.flagged == [2, 3]
    ledger = s.affected[1].memories[0]
    assert ledger.attribute == "python_version" and ledger.value == "3.11" and ledger.scope == "production"
    assert "through App Nimbus" in ledger.reasons[0] and [c.memory_id for c in ledger.changes] == [1]


def test_act3_one_memory_with_two_reasons_and_two_relevant_changes(conn):
    acts(conn, 3)
    s = summary(conn)
    assert shape(s) == {"active": 7, "links": 3, "upstream": ["App Nimbus", "Server Orion"],
                        "downstream": ["App Atlas", "App Ledger", "App Nimbus"], "revalidate": 1, "ignored": 0,
                        "changes": [2, 1],                       # newest first: Nimbus (03-05), then Orion (03-02)
                        "affected": [("App Ledger", [(3, 1, 2)])]}  # the fewest hops of its two reasons
    assert [(c.dependents, c.flagged) for c in s.changes] == [(["App Ledger"], [3]), (["App Nimbus"], [3])]
    assert sorted(c.memory_id for c in s.affected[0].memories[0].changes) == [1, 2]


@pytest.mark.parametrize("upto", [0, 1, 2, 3])
def test_the_numbers_agree_with_the_engine(conn, upto):
    acts(conn, upto)
    report = dependency_impact.find_impacts(conn)
    s = summary(conn, report)
    assert s.report is report
    assert s.needs_revalidation == len(report.reasons()) == sum(len(a.memories) for a in s.affected)
    assert {m.memory_id: m.reasons for a in s.affected for m in a.memories} == report.reasons()
    assert s.dependency_links == len(dependency_impact.dependency_edges(conn)[0])
    assert s.active_memories == active(conn)


# ---------------- ignored links, cycles, environments ----------------

def test_ignored_links_are_counted_apart_and_never_as_links(conn):
    note(conn, "Server Orion uses Python 3.11 in production.", "2026-01-04")
    note(conn, "App Nimbus uses Python 3.11 in production.", "2026-01-04")
    good = depend(conn, "App Nimbus", "Server Orion", "2026-01-05")
    itself = depend(conn, "Server Orion", "Server Orion", "2026-01-05")
    unknown = depend(conn, "App Nimbus", "Server Nowhere", "2026-01-05")
    s = summary(conn)
    assert s.dependency_links == 1 and [e.memory_id for e in s.report.edges] == [good]
    assert [(i.memory_id, "itself" in i.reason, "Server Nowhere" in i.reason) for i in s.ignored] == \
        [(itself, True, False), (unknown, False, True)]
    assert s.upstream_subjects == ["Server Orion"] and s.downstream_subjects == ["App Nimbus"]
    assert s.active_memories == 5 == active(conn)


def test_a_cycle_is_followed_once_and_the_changed_subject_is_never_flagged(conn):
    note(conn, "App Alpha uses Python 3.11 in production.", "2026-01-04")
    beta = note(conn, "App Beta uses Python 3.11 in production.", "2026-01-04")
    depend(conn, "App Alpha", "App Beta", "2026-01-05")
    depend(conn, "App Beta", "App Alpha", "2026-01-05")
    note(conn, "On 2026-03-01, App Alpha migrated to Python 3.12 in production.", "2026-03-02", "SRE Lead", "normal")
    s = summary(conn)
    assert s.upstream_subjects == s.downstream_subjects == ["App Alpha", "App Beta"]
    assert s.needs_revalidation == 1 and shape(s)["affected"] == [("App Beta", [(beta, 1, 1)])]
    assert [c.dependents for c in s.changes] == [["App Beta"]]


def test_a_change_in_another_environment_is_not_relevant(conn):
    note(conn, "Server Orion uses Python 3.11 in production.", "2026-01-04")
    note(conn, "Server Orion uses Python 3.11 in staging.", "2026-01-04")
    atlas = note(conn, "App Atlas uses Python 3.11 in staging.", "2026-01-04")
    depend(conn, "App Atlas", "Server Orion", "2026-01-05", scope="staging")
    note(conn, "On 2026-03-01, Server Orion migrated to Python 3.12 in production.", "2026-03-02", "SRE Lead", "normal")
    s = summary(conn)
    assert len(s.report.changes) == 1 and s.changes == [] and s.needs_revalidation == 0 and s.affected == []
    note(conn, "On 2026-03-03, Server Orion migrated to Python 3.12 in staging.", "2026-03-04", "SRE Lead", "normal")
    s = summary(conn)
    assert len(s.report.changes) == 2 and len(s.changes) == 1 and s.changes[0].change.scope == "staging"
    assert shape(s)["affected"] == [("App Atlas", [(atlas, 1, 1)])]


def test_changes_nobody_watches_are_not_relevant(conn):
    acts(conn, 1)
    note(conn, "On 2026-03-01, Server Zephyr migrated to Python 3.12 in production.", "2026-03-02")  # no new value yet
    note(conn, "Server Zephyr uses Python 3.10 in production.", "2026-01-02")
    note(conn, "On 2026-03-03, Server Zephyr migrated to Python 3.13 in production.", "2026-03-04")
    note(conn, "Server Orion's database host is db-orion-01.", "2026-01-04")
    note(conn, "On 2026-03-05, Server Orion's database host changed to db-orion-02.", "2026-03-06", "SRE Lead",
         "normal")
    s = summary(conn)
    changed = {(c.entity, c.attribute) for c in s.report.changes}
    assert ("Server Orion", "database_host") in changed and any(e == "Server Zephyr" for e, _ in changed)
    assert s.changes == [] and s.needs_revalidation == 0       # an unwatched subject, an unwatched attribute


def test_a_watched_change_that_flags_nothing_now_is_still_listed(conn):
    note(conn, "Server Orion uses Python 3.11 in production.", "2026-01-04")
    depend(conn, "App Nimbus", "Server Orion", "2026-01-05")     # App Nimbus has no facts of its own
    note(conn, "On 2026-03-01, Server Orion migrated to Python 3.12 in production.", "2026-03-02", "SRE Lead", "normal")
    s = summary(conn)
    assert [(c.dependents, c.flagged) for c in s.changes] == [(["App Nimbus"], [])]
    assert s.needs_revalidation == 0 and s.affected == []


def test_the_helpers_take_a_report_and_need_no_database(conn):
    acts(conn, 3)
    report = dependency_impact.find_impacts(conn)
    conn.close()                                     # pure: they only read the report
    assert [c.change.memory_id for c in relevant_changes(report)] == [2, 1]
    assert [(a.entity, a.hops) for a in affected_by_subject(report)] == [("App Ledger", 1)]


def test_subjects_are_ordered_by_hops_then_name(conn):
    for name in ("Server Orion", "App Nimbus", "App Ledger", "App Kappa"):
        note(conn, f"{name} uses Python 3.11 in production.", "2026-01-04")
    depend(conn, "App Nimbus", "Server Orion", "2026-01-05")
    depend(conn, "App Ledger", "App Nimbus", "2026-01-05")
    depend(conn, "App Kappa", "App Nimbus", "2026-01-05")
    note(conn, "On 2026-03-01, Server Orion migrated to Python 3.12 in production.", "2026-03-02", "SRE Lead", "normal")
    assert [(a.entity, a.hops) for a in summary(conn).affected] == \
        [("App Nimbus", 1), ("App Kappa", 2), ("App Ledger", 2)]


# ---------------- read-only ----------------

@pytest.mark.parametrize("upto", [0, 1, 2, 3])
def test_working_out_the_overview_writes_nothing(conn, upto):
    acts(conn, upto)
    before, changes = everything(conn), conn.total_changes
    summary(conn)
    report = dependency_impact.find_impacts(conn)
    relevant_changes(report), affected_by_subject(report)
    assert everything(conn) == before and conn.total_changes == changes and not conn.in_transaction


def test_the_module_contains_no_write_statement():
    source = (config.ROOT / "memorymesh" / "dependency_overview.py").read_text(encoding="utf-8").upper()
    for word in ("INSERT", "UPDATE ", "DELETE", "CREATE", "DROP", "ALTER", "REPLACE INTO", "COMMIT", ".EXECUTESCRIPT"):
        assert word not in source, word


# ---------------- the page (AppTest, temporary files) ----------------

def fingerprint(path) -> str:
    st.cache_resource.clear()                        # release the app's cached connection first
    return hashlib.sha256(open(path, "rb").read()).hexdigest()


@pytest.fixture
def workspace(tmp_path, monkeypatch):
    """Three temporary databases; the dependency one is filled by each test."""
    paths = {name: tmp_path / f"{name}.db" for name in ("mine", "sandbox", "workspace")}
    monkeypatch.setattr(config, "DB_PATH", paths["mine"])
    monkeypatch.setattr(config, "DEMO_DB_PATH", paths["sandbox"])
    monkeypatch.setattr(config, "DEPENDENCY_DB_PATH", paths["workspace"])
    monkeypatch.setattr(config, "EXTRACTION_MODE", "rules")
    for path in paths.values():
        db.connect(path).close()
    st.cache_resource.clear()
    yield paths["workspace"]
    st.cache_resource.clear()


def fill(path, upto: int) -> None:
    c = db.connect(path)
    try:
        acts(c, upto)
    finally:
        c.close()
    st.cache_resource.clear()


def open_overview() -> AppTest:
    at = AppTest.from_file(str(APP), default_timeout=60).run()
    assert not at.exception, at.exception
    at.sidebar.radio(key=state.WORKSPACE_KEY).set_value(state.DEPENDENCY).run()
    assert not at.exception, at.exception
    assert at.title[0].value == "Dependency *overview*"
    return at


def metrics(at) -> dict:
    return {m.label: m.value for m in at.metric}


def text(at) -> str:
    return " ".join([m.value for m in at.markdown] + [c.value for c in at.caption])


def test_page_empty_workspace_shows_how_to_start_not_zeros(workspace):
    at = open_overview()
    assert metrics(at) == {}
    assert "This workspace is empty" in text(at) and "Link two subjects" in text(at)


def test_page_without_links_shows_no_revalidation_count(workspace):
    c = db.connect(workspace)
    note(c, "App Workspace uses Python 3.11 in production.", "2026-01-05")
    c.close()
    st.cache_resource.clear()
    at = open_overview()
    assert metrics(at) == {"Current memories": "1", "Dependency links": "0", "Ignored links": "0"}
    assert "No dependency links yet" in text(at) and "Need revalidation" not in metrics(at)


def test_page_act2_shows_the_exact_numbers_and_the_reasons(workspace):
    fill(workspace, 2)
    before = fingerprint(workspace)
    at = open_overview()
    assert metrics(at) == {"Current memories": "7", "Dependency links": "3", "Upstream subjects": "2",
                           "Downstream subjects": "3", "Need revalidation": "2", "Ignored links": "0"}
    shown = text(at)
    assert "#### App Nimbus" in shown and "#### App Ledger" in shown
    assert shown.index("#### App Nimbus") < shown.index("#### App Ledger")         # closest first
    assert "M2 · 1 hop" in shown and "M3 · 2 hops" in shown and "through App Nimbus" in shown
    assert "Server Orion's Python version (production) changed from 3.11 \\[M1\\] to 3.12 \\[M8\\]" in shown
    assert "Flags M2, M3 now." in shown
    assert [b for b in at.button] == []                                              # nothing to click that writes
    at.run()
    assert not at.exception and fingerprint(workspace) == before


def test_page_act3_lists_both_reasons_and_both_changes(workspace):
    fill(workspace, 3)
    at = open_overview()
    assert metrics(at)["Need revalidation"] == "1"
    shown = text(at)
    assert "M3 · 1 hop" in shown and shown.count("Revalidation:") == 2
    assert shown.index("App Nimbus's Python version") < shown.index("Server Orion's Python version")


def test_page_links_only_to_pages_of_this_workspace(workspace):
    fill(workspace, 2)
    at = open_overview()
    targets = {link.proto.page for link in at.get("page_link")}       # url paths of the pages linked to
    assert targets == {"graph", "ask", "capture", "intelligence"}, targets


# ---------------- Stage 4B: the guided example (AppTest, temporary files) ----------------
#
# The page loads only through state.load_dependency_scenario() (dedicated connection, app lock, one
# transaction). Expected numbers come from the scenario itself: dependency_scenario.load() into a private
# in-memory database (allowed for tests; the page never calls it).

PAGE = config.ROOT / "app_pages" / "dependency_overview.py"
BUTTON = "load_guided_example"
REQUEST_KEY, ATTEMPT_KEY = "dependency_example_requested", "dependency_example_attempt"
PROTECTED = [config.ROOT / "data" / name for name in
             ("memorymesh.db", "memorymesh_demo.db", "dependency_demo.db", "dependency_demo_sandbox.db")]


def real_hashes() -> dict:
    """The real protected files, read only (never opened by SQLite here)."""
    return {p.name: hashlib.sha256(p.read_bytes()).hexdigest() if p.exists() else None for p in PROTECTED}


@pytest.fixture(scope="module")
def expected():
    """(LoadResult, Summary) of the guided example, worked out by the scenario in a private database."""
    c = db.connect(":memory:")
    try:
        result = scenario.load(c)
        return result, summary(c)
    finally:
        c.close()


def row_count(path, table="memories") -> int:
    st.cache_resource.clear()
    c = sqlite3.connect(str(path))
    try:
        return c.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
    finally:
        c.close()


def all_rows(path) -> int:
    st.cache_resource.clear()
    c = sqlite3.connect(str(path))
    try:
        tables = [r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type = 'table' "
                                          "AND name NOT LIKE 'sqlite_%'")]
        return sum(c.execute(f'SELECT COUNT(*) FROM "{t}"').fetchone()[0] for t in tables)
    finally:
        c.close()


def load_buttons(at) -> list:
    return [b for b in at.button if b.label == "Load guided example"]


def test_the_page_keys_and_the_only_loader(expected):
    """The UI uses the app's safe entry point and never the scenario's load() directly."""
    source = PAGE.read_text(encoding="utf-8")
    assert "state.load_dependency_scenario()" in source and "dependency_scenario.load(" not in source
    assert f'"{REQUEST_KEY}"' in source and f'"{ATTEMPT_KEY}"' in source and f'key="{BUTTON}"' in source
    result, s = expected
    assert result.memories == 8 and result.flagged == [2, 3]                    # the Act 2 state
    assert s.needs_revalidation == 2 and [c.change.memory_id for c in s.changes] == [1]


def test_an_empty_workspace_offers_the_guided_example_and_no_numbers(workspace):
    at = open_overview()
    assert [b.key for b in load_buttons(at)] == [BUTTON] and metrics(at) == {}
    shown = text(at)
    assert "Loaded into the **Dependency intelligence** workspace only" in shown
    for _, note_text, *_ in scenario.NOTES:                                    # described from the scenario
        assert note_text.rstrip(".") in shown.replace("\\", "")
    assert "Or start with your own" in shown and at.success == [] and at.error == []


def test_loading_the_guided_example_fills_the_dashboard(workspace, expected):
    result, reference = expected
    hashes_before = real_hashes()
    at = open_overview()
    at.button(key=BUTTON).click().run()
    assert not at.exception, at.exception
    assert len(at.success) == 1 and at.error == []
    assert f"{result.memories} memories; M2, M3 need revalidation" in at.success[0].value
    assert load_buttons(at) == []                                              # gone once there is data
    assert metrics(at) == {"Current memories": str(reference.active_memories),
                           "Dependency links": str(reference.dependency_links),
                           "Upstream subjects": str(len(reference.upstream_subjects)),
                           "Downstream subjects": str(len(reference.downstream_subjects)),
                           "Need revalidation": str(reference.needs_revalidation), "Ignored links": "0"}
    shown = text(at)
    assert "M2 · 1 hop" in shown and "M3 · 2 hops" in shown and "through App Nimbus" in shown
    assert "Flags M2, M3 now." in shown
    assert {link.proto.page for link in at.get("page_link")} >= {"graph", "ask"}
    assert row_count(workspace) == result.memories == 8
    c = db.connect(workspace)
    try:
        assert sorted(dependency_impact.revalidation_reasons(c)) == result.flagged == [2, 3]
    finally:
        c.close()
    st.cache_resource.clear()
    assert real_hashes() == hashes_before
    at.run()                                                                   # still shown right after
    assert len(at.success) == 1 and not at.exception
    at.session_state[ATTEMPT_KEY]["at"] -= 60                                  # a minute later: gone
    at.run()
    assert at.success == [] and not at.exception


def test_the_other_workspaces_are_never_touched(workspace):
    mine, sandbox = workspace.parent / "mine.db", workspace.parent / "sandbox.db"
    before = (fingerprint(mine), fingerprint(sandbox), real_hashes())
    at = open_overview()
    at.button(key=BUTTON).click().run()
    assert len(at.success) == 1
    assert (fingerprint(mine), fingerprint(sandbox), real_hashes()) == before
    assert row_count(mine) == row_count(sandbox) == 0


def test_a_workspace_with_data_shows_no_button_and_cannot_be_loaded(workspace):
    c = db.connect(workspace)
    note(c, "App Workspace uses Python 3.11 in production.", "2026-01-05")
    c.close()
    before = fingerprint(workspace)
    at = open_overview()
    assert load_buttons(at) == [] and metrics(at)["Current memories"] == "1"
    with pytest.raises(scenario.UnsafeScenarioTarget, match="not empty"):
        state.load_dependency_scenario()
    assert fingerprint(workspace) == before


def test_records_without_a_current_memory_still_block_the_example(workspace):
    c = db.connect(workspace)
    db.get_or_create_source(c, "Ops Wiki", "verified")                         # one row, no memories
    c.commit()
    c.close()
    before = fingerprint(workspace)
    at = open_overview()
    assert load_buttons(at) == [] and metrics(at) == {}
    assert "cannot be loaded here" in text(at) and "not empty" in text(at)
    assert fingerprint(workspace) == before


def test_a_marked_demo_database_is_refused(workspace):
    """Refused twice over: the workspace check (Stage 2) stops the app before the page runs, and the loader
    refuses it too."""
    c = sqlite3.connect(str(workspace))
    c.execute(f"PRAGMA application_id = {scenario.DEMO_FILE_MARK}")
    c.close()
    st.cache_resource.clear()
    before = fingerprint(workspace)
    at = AppTest.from_file(str(APP), default_timeout=60).run()
    at.sidebar.radio(key=state.WORKSPACE_KEY).set_value(state.DEPENDENCY).run()
    assert not at.exception and at.title == [] and load_buttons(at) == []
    assert at.sidebar.error and "dependency_demo.py" in at.sidebar.error[0].value
    with pytest.raises(state.WorkspaceConfigError, match="dependency_demo.py"):
        state.load_dependency_scenario()
    assert fingerprint(workspace) == before and all_rows(workspace) == 0


def test_a_workspace_pointing_at_your_memory_is_refused_before_anything_runs(workspace, monkeypatch):
    mine = workspace.parent / "mine.db"
    monkeypatch.setattr(config, "DEPENDENCY_DB_PATH", mine)                   # collides with My memory
    st.cache_resource.clear()
    before = fingerprint(mine)
    at = AppTest.from_file(str(APP), default_timeout=60).run()
    at.sidebar.radio(key=state.WORKSPACE_KEY).set_value(state.DEPENDENCY).run()
    assert at.sidebar.error and load_buttons(at) == [] and at.title == []     # stopped before the page
    assert fingerprint(mine) == before and row_count(mine) == 0


def test_two_sessions_clicking_load_the_example_once(workspace, expected):
    first, second = open_overview(), open_overview()                          # both see the empty workspace
    assert load_buttons(first) and load_buttons(second)
    first.button(key=BUTTON).click().run()
    assert len(first.success) == 1
    second.button(key=BUTTON).click().run()                                   # a stale view clicks too
    assert not second.exception and second.success == []
    assert len(second.error) == 1 and "NOT loaded" in second.error[0].value and "not empty" in second.error[0].value
    assert metrics(second)["Current memories"] == "7"                          # it now shows the loaded data
    assert row_count(workspace) == expected[0].memories                        # loaded exactly once


def test_a_click_queued_after_this_session_loaded_is_ignored(workspace, expected):
    at = open_overview()
    at.button(key=BUTTON).click().run()
    assert at.session_state[ATTEMPT_KEY]["state"] == "loaded"
    before = fingerprint(workspace)
    at.session_state[REQUEST_KEY] = True                                      # a second click, already queued
    at.run()
    assert not at.exception and at.error == [] and len(at.success) == 1       # the real outcome, no false error
    assert fingerprint(workspace) == before and row_count(workspace) == expected[0].memories


@pytest.mark.parametrize("failure", [sqlite3.OperationalError("database is locked"),
                                     RuntimeError("The dependency scenario did not come out as expected"),
                                     scenario.UnsafeScenarioTarget("Refusing to load: test refusal")])
def test_a_failed_load_says_why_and_never_claims_success(workspace, monkeypatch, failure):
    def failing():
        raise failure
    monkeypatch.setattr(state, "load_dependency_scenario", failing)
    at = open_overview()
    at.button(key=BUTTON).click().run()
    assert not at.exception and at.success == []
    assert len(at.error) == 1 and "NOT loaded" in at.error[0].value
    assert str(failure).rstrip(".") in at.error[0].value
    assert metrics(at) == {} and load_buttons(at)                             # still empty; may try again
    assert all_rows(workspace) == 0


def test_data_added_after_the_page_was_drawn_makes_the_real_loader_refuse(workspace):
    at = open_overview()
    c = db.connect(workspace)                                                 # someone else adds a fact meanwhile
    note(c, "App Workspace uses Python 3.11 in production.", "2026-01-05")
    c.close()
    before = fingerprint(workspace)
    at.button(key=BUTTON).click().run()
    assert at.success == [] and len(at.error) == 1 and "not empty" in at.error[0].value
    assert fingerprint(workspace) == before and row_count(workspace) == 1


def test_standard_memory_never_offers_the_guided_example(workspace):
    from ui import navigation as nav
    at = AppTest.from_file(str(APP), default_timeout=60).run()
    for store in (state.MY_MEMORY, state.DEMO_SANDBOX):
        at.sidebar.radio(key=state.STORE_KEY).set_value(store).run()
        for path in nav.paths(state.STANDARD):
            at.switch_page(path).run()
            assert not at.exception, (store, path, at.exception)
            assert load_buttons(at) == [], (store, path)
    with pytest.raises(ValueError):                                           # not a page of Standard memory
        at.switch_page("app_pages/dependency_overview.py")
    assert all_rows(workspace) == 0


def test_an_interrupted_run_still_reports_the_load_it_made(workspace, expected):
    """Streamlit can stop a run at any st.session_state access, for example right after the load when a
    second click arrives. The outcome is already in the attempt record (a plain dict filled in by the load,
    stored before it), so the next run shows the success and does not try again."""
    at = open_overview()
    result = state.load_dependency_scenario()                # the load an interrupted run completed
    at.session_state[ATTEMPT_KEY] = {"state": "loaded", "shown": False, "at": time.time(),
                                     "text": f"Guided example loaded into the Dependency workspace: "
                                             f"{result.memories} memories; M2, M3 need revalidation."}
    at.session_state[REQUEST_KEY] = True                     # the second click, still queued
    before = fingerprint(workspace)
    at.run()
    assert not at.exception and at.error == [] and len(at.success) == 1
    assert "8 memories" in at.success[0].value and metrics(at)["Need revalidation"] == "2"
    assert fingerprint(workspace) == before and row_count(workspace) == expected[0].memories
    at.run()                                                 # a third click's run: the message stays
    assert len(at.success) == 1 and at.error == []
    at.session_state[ATTEMPT_KEY]["at"] -= 60
    at.run()
    assert at.success == [] and at.error == []


def test_the_outcome_is_recorded_in_place_not_written_after_the_load():
    """The page writes the loader's outcome into the attempt dict (attempt.update), never into
    st.session_state after calling the loader."""
    import ast
    tree = ast.parse(PAGE.read_text(encoding="utf-8"))
    load = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "load_example")
    body = ast.unparse(load)
    after = body[body.index("state.load_dependency_scenario()"):]
    assert "st.session_state" not in after and "attempt.update(state='loaded'" in after
    before = body[:body.index("state.load_dependency_scenario()")]
    assert "st.session_state[ATTEMPT_KEY] = attempt" in before


def test_a_run_that_overlaps_a_load_in_progress_waits_and_reports_it(workspace, expected):
    """Fast reruns: the next run can start while this session's load is still running in the previous run.
    It must wait for that load and report it, not start a second load that the loader would refuse."""
    import threading
    at = open_overview()
    attempt = {"state": "loading", "text": "", "at": 0.0, "shown": False}
    at.session_state[ATTEMPT_KEY] = attempt                  # the earlier run, still inside the loader
    at.session_state[REQUEST_KEY] = True                     # the click that started this run

    state.DEPENDENCY_LOAD_LOCK.acquire()                     # the earlier run is inside the loader (holds the lock)

    def earlier_run_finishes():                              # ...and completes its load a moment later
        try:
            c = db.connect(workspace)
            try:
                result = scenario.load(c)
            finally:
                c.close()
        finally:
            state.DEPENDENCY_LOAD_LOCK.release()
        attempt.update(state="loaded", at=time.time(),
                       text=f"Guided example loaded into the Dependency workspace: {result.memories} memories.")

    finisher = threading.Timer(0.5, earlier_run_finishes)
    finisher.start()
    at.run()
    finisher.join()
    assert not at.exception and at.error == []
    assert len(at.success) == 1 and "8 memories" in at.success[0].value
    assert metrics(at)["Need revalidation"] == "2" and row_count(workspace) == expected[0].memories
