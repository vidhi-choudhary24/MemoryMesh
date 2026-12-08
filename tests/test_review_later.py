"""Stage 4D-4: 'Review later' backend (memorymesh/review_later.py) and schema migration 1 (review_deferrals).
Temporary databases only (pytest's tmp_path or memory); rules extraction; no network; data/ is never opened.

The Dependency workspace holds the guided scenario after Act 2 (Server Orion moved from 3.11 [M1] to 3.12 [M8] in
production; App Nimbus [M2] and App Ledger [M3] flagged, App Atlas [M4, staging] not).
"""
import contextlib
import functools
import hashlib
import inspect
import json
import sqlite3
import time
from datetime import date, timedelta
from pathlib import Path

import pytest
import streamlit as st

from memorymesh import config, db, dependency_impact, dependency_scenario as scenario, it_changed as ic, schema
from memorymesh import review_later as rl, revalidation as rv
from memorymesh.dependency_impact import assess_memories, revalidation_reasons, trace
from memorymesh.memory import ingest
from ui import state

from test_write_safety import Gate, Worker, blocked

WHY = "The deployment pipeline log shows the upgrade."
OTHER_TABLES = ("sources", "observations", "entities", "memories", "evidence", "decisions", "memory_history")


# ---------------- fixtures and helpers ----------------

def note(conn, text, source="SRE Lead", trust="normal", date_="2026-03-04"):
    report = ingest(conn, text, source, trust, date_, mode="rules")
    assert report.error is None, report.error
    return report


def fact(conn, entity, attribute, value, scope="production", at="2026-01-08", source="Ops Wiki", trust="verified"):
    report = ingest(conn, f"{entity} {attribute} {value}", source, trust, at, mode="demo",
                    demo_claims=[{"entity": entity, "attribute": attribute, "value": value, "scope": scope}])
    assert report.error is None, report.error
    return report.outcomes[0].memory_id


def acts(conn, upto=2):
    check = scenario.Checks(lambda line: None)
    for act in (scenario.act1, scenario.act2)[:upto]:
        act(conn, check)
    assert check.ok


@contextlib.contextmanager
def version_0():
    """Make databases the way they were made before migration 1 existed."""
    saved = schema.MIGRATIONS
    schema.MIGRATIONS = ()
    try:
        yield
    finally:
        schema.MIGRATIONS = saved


def make_workspace(path, upto=2, v0=False):
    with (version_0() if v0 else contextlib.nullcontext()):
        c = db.connect(path)
        acts(c, upto)
        c.close()


@pytest.fixture
def paths(tmp_path, monkeypatch):
    paths = {name: tmp_path / f"{name}.db" for name in ("mine", "sandbox", "workspace")}
    monkeypatch.setattr(config, "DB_PATH", paths["mine"])
    monkeypatch.setattr(config, "DEMO_DB_PATH", paths["sandbox"])
    monkeypatch.setattr(config, "DEPENDENCY_DB_PATH", paths["workspace"])
    monkeypatch.setattr(config, "EXTRACTION_MODE", "rules")
    for name, subject in (("mine", "Server Mine"), ("sandbox", "Server Sandbox")):
        c = db.connect(paths[name])
        note(c, f"{subject} uses Python 3.11 in production.", "Ops Wiki", "verified", "2026-01-04")
        c.close()
    make_workspace(paths["workspace"])
    st.cache_resource.clear()
    yield paths
    st.cache_resource.clear()


def reader(path):
    return state.get_conn(str(path))


def writer(store=state.DEPENDENCY_WORKSPACE):
    return functools.partial(state.write_connection, store)


def fp(path, memory_id=2):
    return rl.flag_state(reader(path), memory_id).fingerprint


def defer(path, memory_id=2, reason=None, after=None, store=state.DEPENDENCY_WORKSPACE, fingerprint=None):
    return rl.defer_review(writer(store), memory_id, fingerprint or fp(path, memory_id), reason, after)


def sha(path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def dump(path, skip=()) -> str:
    c = sqlite3.connect(str(path))
    try:
        return "\n".join(line for line in c.iterdump() if not any(f'"{t}"' in line for t in skip))
    finally:
        c.close()


def table_rows(path, table) -> list:
    c = sqlite3.connect(str(path))
    try:
        return [tuple(r) for r in c.execute(f"SELECT * FROM {table} ORDER BY rowid")]
    finally:
        c.close()


def deferrals(path) -> list:
    c = sqlite3.connect(str(path))
    c.row_factory = sqlite3.Row
    try:
        return [dict(r) for r in c.execute("SELECT * FROM review_deferrals ORDER BY id")]
    finally:
        c.close()


def snapshot(path) -> dict:
    """Everything a deferral must leave alone: every other table, the trace, the reasons and confidence."""
    c = db.connect(path)
    try:
        result = trace(c)
        flagged = sorted({i.memory_id for i in result.impacts})
        return {"tables": {t: table_rows(path, t) for t in OTHER_TABLES},
                "flags": ic.flag_state(result), "reasons": revalidation_reasons(c),
                "confidence": {m: repr(a) for m, a in assess_memories(c, flagged).items()},
                "counts": (len(flagged), len({id(i.change) for i in result.impacts}), len(result.impacts),
                           len({r.memory_id for r in result.revalidated}))}
    finally:
        c.close()


def status(path, memory_id=2):
    return rl.deferral_status(reader(path), memory_id)


def lock_free() -> bool:
    if not state.WRITE_LOCK.acquire(blocking=False):
        return False
    state.WRITE_LOCK.release()
    return True


def change(path, memory_id, value, source="SRE Lead"):
    prepared = ic.prepare_it_changed(reader(path), memory_id, value, source, WHY)
    outcome = ic.commit_it_changed(writer(), prepared)
    assert outcome.ok, outcome.message
    return outcome


def still_true(path, memory_id):
    prepared = rv.prepare_still_true(reader(path), memory_id, "Ops Wiki", "I checked it in the config today.")
    outcome = rv.commit_still_true(writer(), prepared)
    assert outcome.ok, outcome.message
    return outcome


# ---------------- migration 1 ----------------

def test_migration_1_creates_the_append_only_table_and_nothing_else(tmp_path):
    with version_0():
        old = db.connect(tmp_path / "old.db")
    new = db.connect(tmp_path / "new.db")
    try:
        assert schema.version(old) == 0 and schema.version(new) == 1 == schema.latest_version()
        objects = lambda c: {(r[0], r[1]) for r in c.execute("SELECT type, name FROM sqlite_master")}
        assert objects(new) - objects(old) == {
            ("table", "review_deferrals"), ("index", "idx_review_deferrals_memory"),
            ("index", "idx_review_deferrals_reopened"), ("trigger", "review_deferrals_reopen_matches"),
            ("trigger", "review_deferrals_no_update"), ("trigger", "review_deferrals_no_delete")}
        assert objects(old) <= objects(new)
        columns = [r[1] for r in new.execute("PRAGMA table_info(review_deferrals)")]
        assert columns == ["id", "memory_id", "event", "deferral_id", "fingerprint", "flags", "reason",
                           "review_after", "history_mark", "evidence_mark", "decision_mark", "created_at"]
        for table in OTHER_TABLES:                                    # no existing table changed shape
            assert (list(old.execute(f"PRAGMA table_info({table})")) ==
                    list(new.execute(f"PRAGMA table_info({table})")))
    finally:
        old.close(), new.close()


def test_the_table_is_never_part_of_the_schema_run_on_every_open():
    assert "review_deferrals" not in db.SCHEMA
    assert "review_deferrals" not in inspect.getsource(db)


def test_opening_a_version_0_database_never_adds_the_table(tmp_path):
    path = tmp_path / "v0.db"
    make_workspace(path, v0=True)
    before = sha(path)
    for _ in range(3):
        c = db.connect(path)
        assert schema.version(c) == 0 and not rl.available(c)
        assert schema.status(c).state == schema.BEHIND
        c.close()
    assert sha(path) == before


def test_a_version_0_database_refuses_every_deferral_and_stays_byte_identical(tmp_path, monkeypatch):
    path = tmp_path / "v0.db"
    make_workspace(path, v0=True)
    monkeypatch.setattr(config, "DEPENDENCY_DB_PATH", path)
    st.cache_resource.clear()
    before = sha(path)
    c = db.connect(path)
    state_ = rl.flag_state(c, 2)                                       # reads work: the flags are there
    assert state_ is not None and not rl.available(c)
    assert rl.deferral_status(c, 2).state == rl.NONE and rl.history(c, 2) == []
    message = rl.unavailable_message(c)
    c.close()
    assert "schema version 0" in message and "scripts/migrate.py copy" in message and "never migrates" in message
    for outcome in (rl.defer_review(writer(), 2, state_.fingerprint, "later"),
                    rl.reopen_review(writer(), 2, 1)):
        assert outcome.status == rl.UNAVAILABLE and not outcome.saved and outcome.message == message
    st.cache_resource.clear()
    assert sha(path) == before and lock_free()


def test_a_database_claiming_version_1_without_the_table_is_refused_unchanged(tmp_path, monkeypatch):
    """Defence in depth: availability needs the table itself, not only the version number."""
    path = tmp_path / "tampered.db"
    make_workspace(path, v0=True)
    c = sqlite3.connect(str(path))
    c.execute("PRAGMA user_version = 1")
    c.close()
    monkeypatch.setattr(config, "DEPENDENCY_DB_PATH", path)
    st.cache_resource.clear()
    before = sha(path)
    c = db.connect(path)
    assert schema.version(c) == 1 and not rl.available(c) and rl.deferral_status(c, 2).state == rl.NONE
    fingerprint = rl.flag_state(c, 2).fingerprint
    c.close()
    outcome = rl.defer_review(writer(), 2, fingerprint)
    assert outcome.status == rl.UNAVAILABLE and not outcome.saved
    st.cache_resource.clear()
    assert sha(path) == before


def test_an_explicit_migration_of_a_disposable_copy_keeps_every_record_and_enables_it(tmp_path):
    source, copy = tmp_path / "v0.db", tmp_path / "v0-migrated.db"
    make_workspace(source, v0=True)
    before = sha(source)
    original = sqlite3.connect(str(source))
    digests = schema.table_digests(original)
    original.close()
    report = schema.migrate_copy(source, copy, protected=())
    assert (report.version_before, report.version_after, report.applied) == (0, 1, (1,))
    assert report.integrity == "ok" and set(report.preserved_tables) == set(digests)
    assert sha(source) == before                                       # the source is never changed
    c = sqlite3.connect(str(copy))
    after = schema.table_digests(c, shape=digests)
    c.close()
    assert all(after[t][2] == digests[t][2] for t in digests)          # every existing record, unchanged
    c = db.connect(copy)
    try:
        assert rl.available(c) and c.execute("SELECT COUNT(*) FROM review_deferrals").fetchone()[0] == 0
    finally:
        c.close()

    @contextlib.contextmanager
    def open_copy():
        w = db.connect(copy)
        try:
            yield w
        finally:
            w.close()
    outcome = rl.defer_review(open_copy, 2, rl.flag_state(db.connect(copy), 2).fingerprint)
    assert outcome.status == rl.DEFERRED and outcome.saved


def test_a_failing_migration_1_leaves_the_database_exactly_as_it_was(tmp_path, monkeypatch):
    path = tmp_path / "v0.db"
    make_workspace(path, v0=True)
    monkeypatch.setattr(schema, "_REVIEW_DEFERRALS_SQL", schema._REVIEW_DEFERRALS_SQL + ("THIS IS NOT SQL",))
    c = sqlite3.connect(str(path))
    digests = schema.table_digests(c)
    with pytest.raises(sqlite3.OperationalError):
        schema.migrate(c)
    assert schema.version(c) == 0 and not rl.available(c)
    assert c.execute("SELECT COUNT(*) FROM sqlite_master WHERE name LIKE '%review_deferrals%'").fetchone()[0] == 0
    assert schema.table_digests(c) == digests
    c.close()


def test_a_new_dependency_workspace_gets_the_feature_through_its_initialization(tmp_path, monkeypatch):
    """The intended path: a new Dependency workspace file is created by db.connect (at the latest version) and
    filled by load_dependency_scenario(), the Dependency overview's 'load the guided example'."""
    path = tmp_path / "fresh_workspace.db"
    monkeypatch.setattr(config, "DEPENDENCY_DB_PATH", path)
    monkeypatch.setattr(config, "DB_PATH", tmp_path / "mine.db")
    monkeypatch.setattr(config, "DEMO_DB_PATH", tmp_path / "sandbox.db")
    st.cache_resource.clear()
    loaded = state.load_dependency_scenario()
    assert loaded.flagged == [2, 3]
    c = db.connect(path)
    assert schema.version(c) == 1 and rl.available(c)
    c.close()
    assert defer(path).status == rl.DEFERRED
    st.cache_resource.clear()


def test_the_guided_example_is_never_loaded_into_an_empty_version_0_workspace(tmp_path):
    path = tmp_path / "empty_v0.db"
    with version_0():
        db.connect(path).close()
    before = sha(path)
    c = db.connect(path)
    with pytest.raises(scenario.UnsafeScenarioTarget, match="schema version"):
        scenario.load(c)
    c.close()
    assert sha(path) == before


# ---------------- the fingerprint ----------------

def test_the_fingerprint_is_exactly_the_documented_algorithm(paths):
    c = reader(paths["workspace"])
    result = trace(c)
    rows = c.execute("SELECT id FROM memory_history WHERE field = 'status' AND old_value = 'active' "
                     "AND new_value IN ('historical', 'corrected') ORDER BY changed_at, id").fetchall()
    history = {id(ch): r[0] for ch, r in zip(result.changes, rows)}
    for memory_id in (2, 3):
        impacts = [i for i in result.impacts if i.memory_id == memory_id]
        components = sorted({(history[id(i.change)], i.change.memory_id, i.change.new_memory_id, i.change.change,
                              tuple(i.dependency_ids)) for i in impacts}, key=lambda x: (x[0], x[4], x[1]))
        payload = {"v": 1, "memory": memory_id, "flags": [
            {"change": h, "upstream": u, "successor": s, "kind": k, "links": list(links)}
            for h, u, s, k, links in components]}
        flags = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
        got = rl.flag_state(c, memory_id)
        assert got.flags == flags and got.fingerprint == hashlib.sha256(flags.encode()).hexdigest()
    m2 = json.loads(rl.flag_state(c, 2).flags)
    orion_change = c.execute("SELECT id FROM memory_history WHERE memory_id = 1 AND field = 'status'").fetchone()[0]
    assert m2["flags"] == [{"change": orion_change, "upstream": 1, "successor": 8, "kind": "superseded",
                            "links": [i.dependency_ids for i in result.impacts if i.memory_id == 2][0]}]
    assert rl.flag_state(c, 4) is None and rl.flag_state(c, 8) is None   # not flagged


def test_the_fingerprint_ignores_reason_texts_names_dates_and_order(paths, monkeypatch):
    c = reader(paths["workspace"])
    before = rl.flag_states(c)
    monkeypatch.setattr(dependency_impact, "_reason", lambda *a, **k: "a completely different reason text")
    result = trace(c)
    result.impacts.reverse()                                           # another display order
    for impact in result.impacts:
        impact.path = [name.upper() for name in impact.path]
        impact.last_confirmed = "2030-01-01T00:00:00"
    assert rl.flag_states(c, result) == before


def test_a_second_reason_is_a_second_component_and_another_fingerprint(paths):
    one = rl.flag_state(reader(paths["workspace"]), 2)
    change(paths["workspace"], 8, "3.13")                               # Server Orion again: another reason
    two = rl.flag_state(reader(paths["workspace"]), 2)
    assert len(one.components) == 1 and len(two.components) == 2
    assert two.components[0] == one.components[0] and two.fingerprint != one.fingerprint


def test_changes_are_matched_to_their_history_records_or_nothing(paths):
    c = reader(paths["workspace"])
    result = trace(c)
    assert set(rl._change_history_ids(c, result.changes).values()) == {
        r[0] for r in c.execute("SELECT id FROM memory_history WHERE field = 'status' AND old_value = 'active' "
                                "AND new_value IN ('historical', 'corrected')")}
    with pytest.raises(RuntimeError, match="could not be matched"):
        rl._change_history_ids(c, result.changes[:-1])
    with pytest.raises(RuntimeError, match="could not be matched"):
        rl._change_history_ids(c, list(reversed(result.changes)) + result.changes)


# ---------------- deferring ----------------

def test_a_deferral_writes_one_row_and_nothing_else(paths):
    path = paths["workspace"]
    before, others = snapshot(path), {n: sha(paths[n]) for n in ("mine", "sandbox")}
    state_ = rl.flag_state(reader(path), 2)
    outcome = defer(path, reason="  Waiting for the   platform team. ", after=date.today() + timedelta(days=3))
    assert outcome.status == rl.DEFERRED and outcome.saved and outcome.ok and lock_free()
    assert "still needs revalidation" in outcome.message and "nothing about it was changed" in outcome.message
    st.cache_resource.clear()
    assert snapshot(path) == before                                    # memories, provenance, trace, confidence
    assert {n: sha(paths[n]) for n in ("mine", "sandbox")} == others
    [row] = deferrals(path)
    c = sqlite3.connect(str(path))
    marks = tuple(c.execute(f"SELECT COALESCE(MAX(id), 0) FROM {t}").fetchone()[0]
                  for t in ("memory_history", "evidence", "decisions"))
    c.close()
    assert row == {"id": outcome.deferral_id, "memory_id": 2, "event": "deferred", "deferral_id": None,
                   "fingerprint": state_.fingerprint, "flags": state_.flags,
                   "reason": "Waiting for the platform team.",
                   "review_after": (date.today() + timedelta(days=3)).isoformat(),
                   "history_mark": marks[0], "evidence_mark": marks[1], "decision_mark": marks[2],
                   "created_at": outcome.at}
    s = status(path)
    assert s.state == rl.ACTIVE and s.active and s.deferral_id == outcome.deferral_id
    assert not s.due(date.today().isoformat()) and s.due((date.today() + timedelta(days=3)).isoformat())


def test_reason_and_review_after_are_optional(paths):
    outcome = defer(paths["workspace"], reason="   \n  ", after="")
    assert outcome.ok and (outcome.reason, outcome.review_after) == (None, None)
    assert (deferrals(paths["workspace"])[0]["reason"], deferrals(paths["workspace"])[0]["review_after"]) == (None, None)


@pytest.mark.parametrize("reason, ok", [("line one\nline two", True), ("x" * 500, True), ("x" * 501, False),
                                        ("bell\x07", False), ("zero​width", False), (42, False)])
def test_reasons_are_checked(paths, reason, ok):
    path = paths["workspace"]
    before = sha(path)
    outcome = defer(path, reason=reason)
    assert outcome.ok is ok
    if not ok:
        assert outcome.status == rl.INVALID_REASON and not outcome.saved and sha(path) == before


@pytest.mark.parametrize("after, ok", [(date.today(), True), (date.today().isoformat(), True),
                                       ((date.today() + timedelta(days=400)).isoformat(), True),
                                       ((date.today() - timedelta(days=1)).isoformat(), False),
                                       ("2026-02-30", False), ("next week", False), (20261231, False)])
def test_review_after_dates_are_checked(paths, after, ok):
    path = paths["workspace"]
    before = sha(path)
    outcome = defer(path, after=after)
    assert outcome.ok is ok
    if not ok:
        assert outcome.status == rl.INVALID_DATE and not outcome.saved and sha(path) == before


@pytest.mark.parametrize("memory_id", [1, 4, 5, 8, 999, "2", True, None])
def test_only_a_current_flagged_memory_can_be_deferred(paths, memory_id):
    path = paths["workspace"]
    before = sha(path)
    outcome = rl.defer_review(writer(), memory_id, "0" * 64)
    assert outcome.status == rl.NOT_ELIGIBLE and not outcome.saved and lock_free()
    assert sha(path) == before


def test_flags_that_changed_after_they_were_shown_are_refused(paths):
    path = paths["workspace"]
    shown = fp(path)
    change(path, 8, "3.13")                                             # another reason appears
    before = sha(path)
    outcome = rl.defer_review(writer(), 2, shown)
    assert outcome.status == rl.STALE and not outcome.saved and "changed after it was shown" in outcome.message
    assert sha(path) == before


def test_a_second_deferral_of_the_same_flags_is_refused(paths):
    path = paths["workspace"]
    first = defer(path)
    before = sha(path)
    again = defer(path, reason="once more")
    assert first.ok and again.status == rl.ALREADY_DEFERRED and not again.saved and sha(path) == before
    assert len(deferrals(path)) == 1


def test_an_open_transaction_is_never_joined(paths):
    path = paths["workspace"]
    w = db.connect(path)
    w.execute("BEGIN")

    @contextlib.contextmanager
    def busy():
        yield w
    outcome = rl.defer_review(busy, 2, fp(path))
    assert outcome.status == rl.FAILED and "unfinished transaction" in outcome.message
    assert w.in_transaction
    w.rollback()
    w.close()
    assert deferrals(path) == []


# ---------------- reopening ("Review now") ----------------

def test_review_now_appends_a_reopening_and_never_confirms_anything(paths):
    path = paths["workspace"]
    deferred = defer(path, reason="later")
    before = snapshot(path)
    outcome = rl.reopen_review(writer(), 2, deferred.deferral_id)
    assert outcome.status == rl.REOPENED and outcome.saved and "Nothing was confirmed" in outcome.message
    st.cache_resource.clear()
    assert snapshot(path) == before                                    # still flagged, nothing confirmed
    first, second = deferrals(path)
    assert first["event"] == "deferred" and first["reason"] == "later"   # the deferral is kept, unchanged
    assert (second["event"], second["deferral_id"], second["memory_id"]) == ("reopened", first["id"], 2)
    assert (second["fingerprint"], second["flags"], second["reason"]) == (first["fingerprint"], first["flags"], None)
    s = status(path)
    assert s.state == rl.ENDED and not s.active and s.reopened_at == outcome.at
    assert [r["event"] for r in rl.history(reader(path), 2)] == ["deferred", "reopened"]


def test_a_deferral_is_reopened_at_most_once_and_only_while_it_applies(paths):
    path = paths["workspace"]
    deferred = defer(path)
    assert rl.reopen_review(writer(), 2, deferred.deferral_id).ok
    before = sha(path)
    for memory_id, deferral_id in ((2, deferred.deferral_id), (3, deferred.deferral_id), (2, 999)):
        outcome = rl.reopen_review(writer(), memory_id, deferral_id)
        assert outcome.status == rl.NOT_DEFERRED and not outcome.saved
    assert sha(path) == before
    again = defer(path)                                                 # a new deferral is a new row
    assert again.ok and again.deferral_id != deferred.deferral_id
    change(path, 8, "3.13")                                             # it no longer applies
    before = sha(path)
    assert rl.reopen_review(writer(), 2, again.deferral_id).status == rl.NOT_DEFERRED
    assert sha(path) == before


def test_the_database_itself_keeps_the_table_append_only(paths):
    path = paths["workspace"]
    deferred = defer(path)
    c = sqlite3.connect(str(path))
    c.execute("PRAGMA foreign_keys = ON")
    try:
        for sql in ("UPDATE review_deferrals SET reason = 'edited'", "DELETE FROM review_deferrals"):
            with pytest.raises(sqlite3.DatabaseError, match="append-only"):
                c.execute(sql)
        columns = ("memory_id, event, deferral_id, fingerprint, flags, history_mark, evidence_mark, decision_mark, "
                   "created_at")
        with pytest.raises(sqlite3.DatabaseError, match="same memory"):        # a reopening of another memory
            c.execute(f"INSERT INTO review_deferrals ({columns}) VALUES (3, 'reopened', ?, ?, '{{}}', 0, 0, 0, 'x')",
                      (deferred.deferral_id, "0" * 64))
        with pytest.raises(sqlite3.IntegrityError, match="CHECK"):              # a deferral naming another
            c.execute(f"INSERT INTO review_deferrals ({columns}) VALUES (2, 'deferred', ?, ?, '{{}}', 0, 0, 0, 'x')",
                      (deferred.deferral_id, "0" * 64))
        with pytest.raises(sqlite3.IntegrityError, match="CHECK"):              # not a sha256
            c.execute(f"INSERT INTO review_deferrals ({columns}) VALUES (2, 'deferred', NULL, 'abc', '{{}}', 0, 0, 0, 'x')")
        with pytest.raises(sqlite3.IntegrityError, match="FOREIGN KEY"):        # an unknown memory
            c.execute(f"INSERT INTO review_deferrals ({columns}) VALUES (999, 'deferred', NULL, ?, '{{}}', 0, 0, 0, 'x')",
                      ("0" * 64,))
        c.execute(f"INSERT INTO review_deferrals ({columns}) VALUES (2, 'reopened', ?, ?, '{{}}', 0, 0, 0, 'x')",
                  (deferred.deferral_id, "0" * 64))
        with pytest.raises(sqlite3.IntegrityError, match="UNIQUE"):             # reopened twice
            c.execute(f"INSERT INTO review_deferrals ({columns}) VALUES (2, 'reopened', ?, ?, '{{}}', 0, 0, 0, 'x')",
                      (deferred.deferral_id, "0" * 64))
    finally:
        c.rollback()
        c.close()
    assert len(deferrals(path)) == 1


# ---------------- when a deferral stops applying, and never comes back ----------------

def test_a_new_upstream_reason_ends_it(paths):
    path = paths["workspace"]
    assert defer(path).ok
    change(path, 8, "3.13")
    s = status(path)
    assert s.state == rl.INACTIVE and "what flags it has changed since it was deferred" in s.why
    assert "a value it depends on changed" in s.why


def test_a_cleared_flag_ends_it(paths):
    path = paths["workspace"]
    assert defer(path).ok
    still_true(path, 2)
    s = status(path)
    assert s.state == rl.INACTIVE and s.why[0] == "it no longer needs revalidation (its flag was cleared)"


def test_a_superseded_memory_ends_it(paths):
    path = paths["workspace"]
    assert defer(path).ok
    change(path, 2, "3.12")
    s = status(path)
    assert s.state == rl.INACTIVE and s.why[0] == "it is no longer the current value"


def test_unrelated_saves_leave_it_in_place(paths):
    path = paths["workspace"]
    assert defer(path).ok and defer(path, 3).ok
    still_true(path, 3)                                                 # another flagged memory, downstream
    change(path, 4, "3.12")                                             # App Atlas (staging): not upstream of it
    c = db.connect(path)
    note(c, "Server Vega uses Python 3.10 in production.")              # a new, unrelated subject
    c.close()
    assert status(path).state == rl.ACTIVE
    assert status(path, 3).state == rl.INACTIVE                         # M3's own flag was cleared


def test_an_ended_deferral_never_comes_back_even_when_the_flags_return_exactly(paths):
    """Server Orion gets an upstream (Server Vega), which then changes: App Nimbus has another reason, so the
    deferral ends. The new link is then ended: M2's flags are exactly what was deferred. The deferral stays ended."""
    path = paths["workspace"]
    deferred_flags = rl.flag_state(reader(path), 2)
    assert defer(path).ok
    c = db.connect(path)
    vega = fact(c, "Server Vega", "python_version", "3.10", at="2026-01-09")
    link = fact(c, "Server Orion", "depends_on_python_version", "Server Vega", scope="general", at="2026-01-09")
    c.close()
    st.cache_resource.clear()
    change(path, vega, "3.11")                                          # a second reason for App Nimbus
    assert len(rl.flag_state(reader(path), 2).components) == 2 and status(path).state == rl.INACTIVE
    c = sqlite3.connect(str(path))
    with c:                                                             # the link ends, as history records it
        c.execute("UPDATE memories SET status = 'historical', superseded_at = '2026-05-01T00:00:00' WHERE id = ?",
                  (link,))
        c.execute("INSERT INTO memory_history (memory_id, change, field, old_value, new_value, changed_at) "
                  "VALUES (?, 'ended', 'status', 'active', 'historical', '2026-05-01T00:00:00')", (link,))
    c.close()
    st.cache_resource.clear()
    assert rl.flag_state(reader(path), 2) == deferred_flags             # exactly what was deferred
    s = status(path)
    assert s.state == rl.INACTIVE and s.fingerprint == deferred_flags.fingerprint
    assert "a dependency link on its path changed" in s.why and "a value it depends on changed" in s.why
    assert defer(path).ok and status(path).state == rl.ACTIVE           # a new deferral is a new decision


@pytest.mark.parametrize("event, why", [
    ("evidence", "new evidence was recorded for it"),
    ("decision", "a decision about it was recorded"),
    ("own_history", "its own record changed"),
    ("link_history", "a dependency link on its path changed")])
def test_any_relevant_event_after_it_ends_it_even_if_the_flags_look_the_same(paths, event, why):
    path = paths["workspace"]
    assert defer(path).ok
    c = sqlite3.connect(str(path))
    link = [i.dependency_ids for i in trace(db.connect(path)).impacts if i.memory_id == 2][0][0]
    sql = {"evidence": ("INSERT INTO evidence (memory_id, source_id, observation_id, added_at) VALUES "
                        "(2, (SELECT id FROM sources WHERE trust_level = 'normal' LIMIT 1), "
                        "(SELECT MIN(id) FROM observations WHERE id NOT IN (SELECT observation_id FROM evidence WHERE memory_id = 2)), "
                        "'2020-01-01T00:00:00')", ()),
           "decision": ("INSERT INTO decisions (memory_id, decision, sub_type, explanation, decided_by, created_at) "
                        "VALUES (2, 'REVIEW', 'conflict', 'x', 'rules', '2020-01-01T00:00:00')", ()),
           "own_history": ("INSERT INTO memory_history (memory_id, change, changed_at) VALUES (2, 'noted', "
                           "'2020-01-01T00:00:00')", ()),
           "link_history": ("INSERT INTO memory_history (memory_id, change, changed_at) VALUES (?, 'noted', "
                            "'2020-01-01T00:00:00')", (link,))}[event]
    with c:
        c.execute(*sql)
    c.close()
    st.cache_resource.clear()
    s = status(path)
    assert s.state == rl.INACTIVE and why in s.why


def test_only_the_latest_deferral_counts(paths):
    path = paths["workspace"]
    first = defer(path)
    change(path, 8, "3.13")
    second = defer(path)
    assert second.ok and status(path).deferral_id == second.deferral_id and status(path).active
    assert [r["event"] for r in deferrals(path)] == ["deferred", "deferred"]


# ---------------- persistence ----------------

def test_a_deferral_survives_closing_everything_and_reopening(paths):
    path = paths["workspace"]
    deferred = defer(path, reason="after the upgrade window")
    st.cache_resource.clear()                                           # every cached connection is closed
    c = db.connect(path)
    s = rl.deferral_status(c, 2)
    c.close()
    assert s.active and s.deferral_id == deferred.deferral_id and s.reason == "after the upgrade window"


# ---------------- one transaction: failures save nothing ----------------

def failing_writer(path, when):
    """open_writer for `path` whose connection fails at BEGIN, at the INSERT, at the verification read or at
    COMMIT."""
    class Failing(sqlite3.Connection):
        def execute(self, sql, *args):
            text = sql.strip().upper()
            if (when == "begin" and text.startswith("BEGIN")) or \
                    (when == "insert" and text.startswith("INSERT INTO REVIEW_DEFERRALS")) or \
                    (when == "verify" and text.startswith("SELECT * FROM REVIEW_DEFERRALS WHERE ID")):
                raise sqlite3.OperationalError(f"disk I/O error (injected at {when})")
            return super().execute(sql, *args)

        def commit(self):
            if when == "commit":
                raise sqlite3.OperationalError("disk I/O error (injected at commit)")
            return super().commit()

    @contextlib.contextmanager
    def open_writer():
        with state.WRITE_LOCK:
            c = sqlite3.connect(str(path), factory=Failing)
            c.row_factory = sqlite3.Row
            c.execute("PRAGMA foreign_keys = ON")
            try:
                yield c
            finally:
                if c.in_transaction:
                    c.rollback()
                c.close()
    return open_writer


@pytest.mark.parametrize("when", ["begin", "insert", "verify", "commit"])
def test_a_database_failure_at_any_step_saves_nothing(paths, when):
    path = paths["workspace"]
    before = dump(path)
    outcome = rl.defer_review(failing_writer(path, when), 2, fp(path))
    assert outcome.status == rl.FAILED and not outcome.saved and "rolled back" in outcome.message
    assert dump(path) == before and lock_free()


def test_a_write_that_changed_more_than_one_row_is_rolled_back(paths):
    path = paths["workspace"]
    c = sqlite3.connect(str(path))
    with c:
        c.execute("CREATE TRIGGER extra AFTER INSERT ON review_deferrals BEGIN "
                  "INSERT INTO llm_cache (key, response, created_at) VALUES ('x', 'y', 'z'); END")
    c.close()
    before = dump(path)
    outcome = defer(path)
    assert outcome.status == rl.FAILED and "not written as expected" in outcome.message and not outcome.saved
    assert dump(path) == before


def test_commit_happens_once_after_the_insert_is_verified(paths):
    path, calls = paths["workspace"], []

    class Recording(sqlite3.Connection):
        def execute(self, sql, *args):
            calls.append(sql.strip().split()[0].upper() + (" review_deferrals" if "review_deferrals" in sql else ""))
            return super().execute(sql, *args)

        def commit(self):
            calls.append("COMMIT")
            return super().commit()

    @contextlib.contextmanager
    def open_writer():
        c = sqlite3.connect(str(path), factory=Recording)
        c.row_factory = sqlite3.Row
        try:
            yield c
        finally:
            c.close()
    assert rl.defer_review(open_writer, 2, fp(path)).ok
    assert calls.count("COMMIT") == 1 and calls.count("BEGIN") == 1
    assert calls.index("BEGIN") < calls.index("INSERT review_deferrals") < calls.index("COMMIT")
    assert calls.index("INSERT review_deferrals") < len(calls) - 1 - calls[::-1].index("SELECT review_deferrals") \
        < calls.index("COMMIT")


def test_a_programming_error_is_not_hidden_and_nothing_is_saved(paths, monkeypatch):
    path = paths["workspace"]
    before = dump(path)
    monkeypatch.setattr(rl, "_marks", lambda conn: 1 / 0)
    with pytest.raises(ZeroDivisionError):
        defer(path)
    assert dump(path) == before and lock_free()


# ---------------- overlapping writers ----------------

def test_two_overlapping_deferrals_save_one(paths, monkeypatch):
    path = paths["workspace"]
    shown = fp(path)
    gate = Gate(monkeypatch, rl, "_marks")                              # A pauses inside its transaction
    a = Worker(lambda: rl.defer_review(writer(), 2, shown, "A"))
    b = Worker(lambda: rl.defer_review(writer(), 2, shown, "B"))
    a.start()
    assert gate.entered.wait(5)
    b.start()
    assert blocked(b)                                                   # B waits for the write lock
    gate.release.set()
    a.finish(), b.finish()
    assert a.error is None and b.error is None
    assert a.result.ok and b.result.status == rl.ALREADY_DEFERRED and not b.result.saved
    assert [(r["event"], r["reason"]) for r in deferrals(path)] == [("deferred", "A")]


def test_two_overlapping_reopenings_save_one(paths, monkeypatch):
    path = paths["workspace"]
    deferred = defer(path)
    gate = Gate(monkeypatch, rl, "_marks")
    a = Worker(lambda: rl.reopen_review(writer(), 2, deferred.deferral_id))
    b = Worker(lambda: rl.reopen_review(writer(), 2, deferred.deferral_id))
    a.start()
    assert gate.entered.wait(5)
    b.start()
    assert blocked(b)
    gate.release.set()
    a.finish(), b.finish()
    assert a.result.ok and b.result.status == rl.NOT_DEFERRED
    assert [r["event"] for r in deferrals(path)] == ["deferred", "reopened"]


def test_another_process_writing_makes_it_fail_with_nothing_saved(paths):
    path = paths["workspace"]
    other = sqlite3.connect(str(path), timeout=0.1)
    other.execute("BEGIN IMMEDIATE")                                    # another process holds the write lock
    try:
        @contextlib.contextmanager
        def impatient():
            c = sqlite3.connect(str(path), timeout=0.2)
            c.row_factory = sqlite3.Row
            try:
                yield c
            finally:
                c.close()
        outcome = rl.defer_review(impatient, 2, fp(path))
    finally:
        other.rollback()
        other.close()
    assert outcome.status == rl.FAILED and "locked" in outcome.message and deferrals(path) == []


def test_a_deferral_and_a_still_true_at_once_are_serialised(paths, monkeypatch):
    path = paths["workspace"]
    shown = fp(path)
    prepared = rv.prepare_still_true(reader(path), 2, "Ops Wiki", "I checked it in the config today.")
    gate = Gate(monkeypatch, rl, "_marks")
    a = Worker(lambda: rl.defer_review(writer(), 2, shown))
    b = Worker(lambda: rv.commit_still_true(writer(), prepared))
    a.start()
    assert gate.entered.wait(5)
    b.start()
    assert blocked(b)
    gate.release.set()
    a.finish(), b.finish()
    assert a.result.ok and b.result.ok                                  # a deferral does not stale a check
    assert status(path).state == rl.INACTIVE                            # and the confirmation ended it


# ---------------- Still True and It changed are unaffected ----------------

def test_checks_made_before_a_deferral_still_save_after_it(paths):
    path = paths["workspace"]
    st_check = rv.prepare_still_true(reader(path), 3, "Ops Wiki", "I checked it in the config today.")
    first = defer(path, 2)
    assert first.ok and defer(path, 3).ok                               # deferrals between check and save
    assert rv.commit_still_true(writer(), st_check).ok
    # Timestamps have one-second resolution: a check prepared in the same second as that confirmation and saved in
    # a later second is refused as stale by It changed's forecast check, with or without Review later (a Stage 4D-3
    # behaviour, reproduced on the unchanged baseline). Prepare it in a later second so only deferrals intervene.
    second = int(time.time())
    while int(time.time()) == second:
        time.sleep(0.02)
    ic_check = ic.prepare_it_changed(reader(path), 8, "3.13", "SRE Lead", WHY)
    assert rl.reopen_review(writer(), 2, first.deferral_id).ok and defer(path, 2).ok   # a reopening and a deferral
    assert ic.commit_it_changed(writer(), ic_check).ok


def test_still_true_and_it_changed_stay_available_on_a_deferred_memory(paths):
    path = paths["workspace"]
    assert defer(path).ok
    assert rv.prepare_still_true(reader(path), 2, "Ops Wiki", "I checked it in the config today.") is not None
    assert ic.prepare_it_changed(reader(path), 2, "3.12", "Config Scanner", WHY) is not None
    still_true(path, 2)


# ---------------- workspaces ----------------

def test_the_backend_writes_only_the_store_it_is_given(paths, tmp_path, monkeypatch):
    workspace_before = sha(paths["workspace"])
    make_workspace(tmp_path / "standard_with_links.db")
    monkeypatch.setattr(config, "DB_PATH", tmp_path / "standard_with_links.db")
    st.cache_resource.clear()
    standard = tmp_path / "standard_with_links.db"
    assert defer(standard, store=state.MY_MEMORY).ok                    # workspace-independent backend
    assert len(deferrals(standard)) == 1 and sha(paths["workspace"]) == workspace_before
    assert status(paths["workspace"]).state == rl.NONE


def test_a_store_without_flags_offers_nothing_to_defer(paths):
    before = sha(paths["mine"])
    c = reader(paths["mine"])
    assert rl.flag_states(c) == {} and rl.available(c)
    outcome = rl.defer_review(writer(state.MY_MEMORY), 1, "0" * 64)
    assert outcome.status == rl.NOT_ELIGIBLE and sha(paths["mine"]) == before


# ---------------- contracts ----------------

def test_the_backend_does_not_import_streamlit():
    assert "streamlit" not in inspect.getsource(rl)


def test_reads_never_write(paths):
    path = paths["workspace"]
    assert defer(path).ok
    before = sha(path)
    c = db.connect(path)
    for memory_id in (1, 2, 3, 4, 999):
        rl.deferral_status(c, memory_id), rl.history(c, memory_id), rl.flag_state(c, memory_id)
    rl.flag_states(c), rl.available(c), rl.unavailable_message(c)
    c.close()
    assert sha(path) == before
