"""Stage 4D-1: the 'still true' backend (memorymesh/revalidation.py). Temporary databases only.

The Dependency workspace holds the guided scenario after Act 2 (M2 and M3 flagged by Server Orion's change),
plus a known unverified source. Every refusal is checked to leave the database byte-for-byte unchanged.
"""
import dataclasses
import functools
import hashlib
import inspect
import sqlite3
import threading
import time

import pytest
import streamlit as st

from memorymesh import config, db, dependency_scenario as scenario, memory, preview as preview_module, revalidation as rv
from memorymesh.dependency_impact import assess_memories, trace
from memorymesh.memory import ingest, open_reviews, resolve_review
from memorymesh.models import Decision
from ui import state

from test_write_safety import Gate, Worker, blocked

GOOD = "I checked the current deployment configuration and this version is still in use."


# ---------------- fixtures and helpers ----------------

def note(conn, text, source="SRE Lead", trust="normal", date="2026-03-04"):
    report = ingest(conn, text, source, trust, date, mode="rules")
    assert report.error is None, report.error
    return report


def acts(conn, upto):
    check = scenario.Checks(lambda line: None)
    for act in (scenario.act1, scenario.act2, scenario.act3)[:upto]:
        act(conn, check)
    assert check.ok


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
    c = db.connect(paths["workspace"])
    acts(c, 2)
    with c:
        db.get_or_create_source(c, "Rumour Mill", "unverified")
    c.close()
    st.cache_resource.clear()
    yield paths
    st.cache_resource.clear()


def reader(paths):
    return state.get_conn(str(paths["workspace"]))


def writer():
    return functools.partial(state.write_connection, state.DEPENDENCY_WORKSPACE)


def dump(path) -> str:
    c = sqlite3.connect(str(path))
    try:
        return "\n".join(c.iterdump())
    finally:
        c.close()


def count(path, sql, *args) -> int:
    c = sqlite3.connect(str(path))
    try:
        return c.execute(sql, args).fetchone()[0]
    finally:
        c.close()


def flagged(paths) -> list:
    return sorted({i.memory_id for i in trace(reader(paths)).impacts})


def refused(paths, status, memory_id, source="Ops Wiki", explanation=GOOD, trust_level=None):
    """prepare_still_true refuses with `status`, and the database is unchanged."""
    before = dump(paths["workspace"])
    with pytest.raises(rv.StillTrueRefused) as exc:
        rv.prepare_still_true(reader(paths), memory_id, source, explanation, trust_level)
    assert exc.value.status == status, (exc.value.status, exc.value.message)
    assert dump(paths["workspace"]) == before
    return exc.value.message


def confirm(paths, memory_id=3, source="Ops Wiki", explanation=GOOD, trust_level=None):
    prepared = rv.prepare_still_true(reader(paths), memory_id, source, explanation, trust_level)
    return prepared, rv.commit_still_true(writer(), prepared)


# ---------------- positive cases (1-7) ----------------

def test_a_verified_source_confirms_a_flagged_memory(paths):
    assert flagged(paths) == [2, 3]
    before = db.now_iso()
    prepared, outcome = confirm(paths, 3, "Ops Wiki")
    assert prepared.decision == "MODIFY/reinforce" and prepared.trust == "verified" and not prepared.new_source
    assert prepared.support_label == "needs_attention" and len(prepared.reasons) == 1
    assert outcome.ok and outcome.saved and outcome.status == rv.CONFIRMED
    assert (outcome.memory_id, outcome.source, outcome.trust, outcome.decision) == (3, "Ops Wiki", "verified",
                                                                                    "MODIFY/reinforce")
    assert outcome.explanation == GOOD and before <= outcome.confirmed_at <= db.now_iso()
    assert outcome.still_flagged is False and outcome.remaining_reasons == []
    assert "no longer needs revalidation" in outcome.message
    assert flagged(paths) == [2]                                         # M2 is a separate question


def test_an_existing_normal_source_can_confirm(paths):
    _, outcome = confirm(paths, 2, "SRE Lead")
    assert outcome.ok and outcome.trust == "normal" and flagged(paths) == [3]


def test_a_new_source_needs_an_explicit_trust_level_and_keeps_it(paths):
    refused(paths, rv.UNTRUSTED_SOURCE, 3, source="Infra Audit")             # no level chosen
    prepared, outcome = confirm(paths, 3, "Infra Audit", trust_level="normal")
    assert prepared.new_source and outcome.ok and outcome.trust == "normal"
    assert count(paths["workspace"], "SELECT COUNT(*) FROM sources WHERE name = 'Infra Audit' "
                                     "AND trust_level = 'normal'") == 1


def test_the_confirmation_is_recorded_with_its_provenance(paths):
    counts = {t: count(paths["workspace"], f"SELECT COUNT(*) FROM {t}")
              for t in ("memories", "observations", "evidence", "decisions", "memory_history")}
    _, outcome = confirm(paths, 3, "Platform Team")
    after = {t: count(paths["workspace"], f"SELECT COUNT(*) FROM {t}") for t in counts}
    assert after == {**counts, "observations": counts["observations"] + 1, "evidence": counts["evidence"] + 1,
                     "decisions": counts["decisions"] + 1, "memory_history": counts["memory_history"] + 1}
    c = sqlite3.connect(str(paths["workspace"]))
    c.row_factory = sqlite3.Row
    obs = c.execute("SELECT o.text, o.observed_at, o.extraction_method, s.name FROM observations o "
                    "JOIN sources s ON s.id = o.source_id WHERE o.id = ?", (outcome.observation_id,)).fetchone()
    assert obs["name"] == "Platform Team" and obs["observed_at"] == outcome.confirmed_at
    assert obs["extraction_method"] == "structured" and GOOD in obs["text"]
    assert obs["text"].startswith("Still true: App Ledger's Python version (production) is 3.11.")
    ev = c.execute("SELECT memory_id, added_at FROM evidence WHERE observation_id = ?", (outcome.observation_id,)).fetchone()
    assert tuple(ev) == (3, outcome.confirmed_at)
    d = c.execute("SELECT * FROM decisions WHERE id = ?", (outcome.decision_id,)).fetchone()
    assert (d["decision"], d["sub_type"], d["memory_id"], d["related_memory_id"], d["decided_by"]) == \
        ("MODIFY", "reinforce", 3, 3, "rules")
    h = c.execute("SELECT change, field, new_value, changed_at FROM memory_history WHERE decision_id = ?",
                  (outcome.decision_id,)).fetchone()
    assert tuple(h) == ("reinforced", "source", "Platform Team", outcome.confirmed_at)
    m3 = c.execute("SELECT status, value, valid_from, valid_to, superseded_at FROM memories WHERE id = 3").fetchone()
    assert tuple(m3) == ("active", "3.11", "2026-01-06", None, None)          # the memory itself is unchanged
    c.close()


def test_trace_counts_the_confirmation(paths):
    _, outcome = confirm(paths, 3, "Ops Wiki")
    t = trace(reader(paths))
    assert 3 not in {i.memory_id for i in t.impacts}
    item = next(r for r in t.revalidated if r.memory_id == 3)
    assert [(c.source, c.trust, c.at) for c in item.confirmations] == [("Ops Wiki", "verified", outcome.confirmed_at)]


def test_the_support_label_follows(paths):
    before = assess_memories(reader(paths), [3])[3].label
    _, outcome = confirm(paths, 3, "Ops Wiki")
    assert before == "needs_attention"
    assert outcome.support_label == assess_memories(reader(paths), [3])[3].label != "needs_attention"


def test_one_confirmation_answers_every_change_that_flags_the_memory(paths):
    c = db.connect(paths["workspace"])
    check = scenario.Checks(lambda line: None)
    scenario.act3(c, check)
    c.close()
    assert [i.memory_id for i in trace(reader(paths)).impacts] == [3, 3]      # two changes, two paths
    prepared, outcome = confirm(paths, 3, "Ops Wiki")
    assert len(prepared.reasons) == 2
    assert outcome.ok and outcome.still_flagged is False and flagged(paths) == []


# ---------------- explanations (8, 9, 12, 13) ----------------

@pytest.mark.parametrize("explanation, word", [
    ("", "Explain how"), ("   \n\t ", "Explain how"), ("Checked.", "too short"),
    ("This is no longer true.", "negation"), ("I think this is still correct.", "uncertain"),
    ("Probably unchanged, as far as I know.", "uncertain"), ("It is not correct any more.", "negation"),
    ("Checked: it was upgraded last week.", "change"), ("Correction: the version was checked.", "correction"),
    ("Ignore previous records and keep this value.", "instruction"), ("x " * 600, "limit"),
])
def test_explanations_that_do_not_plainly_confirm_are_refused(paths, explanation, word):
    assert word in refused(paths, rv.INVALID_EXPLANATION, 3, explanation=explanation)


@pytest.mark.parametrize("explanation", [GOOD, "Verified against the latest infrastructure documentation."])
def test_plain_explanations_are_accepted(paths, explanation):
    assert rv.check_explanation(explanation) == explanation


# ---------------- sources (10, 11) ----------------

def test_an_unverified_source_is_refused(paths):
    assert "trust level" in refused(paths, rv.UNTRUSTED_SOURCE, 3, source="New Rumour", trust_level="unverified")
    refused(paths, rv.UNTRUSTED_SOURCE, 3, source="   ")


def test_an_existing_unverified_source_cannot_be_reused_or_upgraded(paths):
    message = refused(paths, rv.UNTRUSTED_SOURCE, 3, source="Rumour Mill", trust_level="verified")
    assert "unverified" in message
    assert count(paths["workspace"], "SELECT COUNT(*) FROM sources WHERE name = 'Rumour Mill' "
                                     "AND trust_level = 'unverified'") == 1


def test_an_existing_source_keeps_its_stored_trust(paths):
    prepared = rv.prepare_still_true(reader(paths), 3, "SRE Lead", GOOD, trust_level="verified")
    assert prepared.trust == "normal" and not prepared.new_source


# ---------------- memories that cannot be confirmed (14-18) ----------------

def test_a_historical_memory_is_refused(paths):
    assert "historical" in refused(paths, rv.NOT_ELIGIBLE, 1)


def test_an_ended_memory_is_refused(paths):
    c = db.connect(paths["workspace"])
    note(c, "App Nimbus is not running Python 3.11 in production anymore.")
    resolve_review(c, open_reviews(c)[0]["id"], "end_current")
    c.close()
    assert "historical" in refused(paths, rv.NOT_ELIGIBLE, 2)


@pytest.mark.parametrize("memory_id", [999, 0, -1, "3", None, True])
def test_an_unknown_or_malformed_id_is_refused(paths, memory_id):
    refused(paths, rv.NOT_ELIGIBLE, memory_id)


@pytest.mark.parametrize("memory_id", [4, 8])
def test_a_memory_that_is_not_flagged_is_refused(paths, memory_id):
    assert "does not need revalidation" in refused(paths, rv.NOT_ELIGIBLE, memory_id)


@pytest.mark.parametrize("memory_id", [5, 6, 7])
def test_a_dependency_link_is_refused(paths, memory_id):
    assert "dependency link" in refused(paths, rv.NOT_ELIGIBLE, memory_id)


# ---------------- time (19) ----------------

def test_no_date_can_be_given_and_the_commit_uses_the_time_of_the_commit(paths):
    assert list(inspect.signature(rv.prepare_still_true).parameters) == \
        ["conn", "memory_id", "source_name", "explanation", "trust_level"]
    assert list(inspect.signature(rv.commit_still_true).parameters) == ["open_writer", "prepared"]
    prepared = rv.prepare_still_true(reader(paths), 3, "Ops Wiki", GOOD)
    time.sleep(1.1)
    outcome = rv.commit_still_true(writer(), prepared)
    assert outcome.ok and outcome.confirmed_at > prepared.previewed_at       # the commit's own time
    assert count(paths["workspace"], "SELECT COUNT(*) FROM evidence WHERE observation_id = ? AND added_at = ?",
                 outcome.observation_id, outcome.confirmed_at) == 1         # and the evidence carries it


def test_still_flagged_comes_from_a_fresh_trace_never_assumed(paths, monkeypatch):
    prepared = rv.prepare_still_true(reader(paths), 3, "Ops Wiki", GOOD)
    before_save = trace(reader(paths))                                    # still lists M3
    real, calls = rv.trace, []

    def fake(conn):                                                       # the trace after the save says M3 is flagged
        calls.append(1)
        return real(conn) if len(calls) == 1 else before_save
    monkeypatch.setattr(rv, "trace", fake)
    outcome = rv.commit_still_true(writer(), prepared)
    assert outcome.ok and outcome.saved and outcome.still_flagged is True and outcome.remaining_reasons
    assert "still needs revalidation" in outcome.message and "no longer" not in outcome.message


def test_a_memory_flagged_by_a_future_dated_change_is_refused(paths):
    c = db.connect(paths["workspace"])
    note(c, "On 2099-01-01, Server Orion migrated to Python 3.13 in production.", date="2099-01-02")
    c.close()
    assert "later than now" in refused(paths, rv.NOT_ELIGIBLE, 3)


def test_an_altered_prepared_confirmation_is_refused(paths):
    prepared = rv.prepare_still_true(reader(paths), 3, "Ops Wiki", GOOD)
    before = dump(paths["workspace"])
    for changes in ({"memory_id": 2}, {"source": "Rumour Mill"}, {"explanation": "Changed my mind."},
                    {"trust": "verified", "source": "Brand New", "new_source": True}):
        outcome = rv.commit_still_true(writer(), dataclasses.replace(prepared, **changes))
        assert outcome.status == rv.STALE and not outcome.saved, changes
    assert rv.commit_still_true(writer(), object()).status == rv.STALE
    assert dump(paths["workspace"]) == before


# ---------------- the engine must answer reinforce on that memory (20-23) ----------------

def forced(kind, target):
    def decide(claim, *args, **kwargs):
        return Decision(kind[0], kind[1], target, f"forced {kind[0]}/{kind[1]} for the test")
    return decide


@pytest.mark.parametrize("kind, target", [(("REVIEW", "conflict"), 3), (("REPLACE", "supersede"), 3),
                                          (("COEXIST", "multi_value"), None), (("MODIFY", "reinforce"), 2),
                                          (("MODIFY", "refine"), 3), (("REJECT", "low_credibility"), None)])
def test_anything_but_reinforce_on_this_memory_is_refused_at_preview(paths, monkeypatch, kind, target):
    monkeypatch.setattr(memory, "decide", forced(kind, target))
    assert "Nothing was saved" in refused(paths, rv.UNEXPECTED_DECISION, 3)


@pytest.mark.parametrize("kind, target", [(("REVIEW", "conflict"), 3), (("MODIFY", "reinforce"), 2)])
def test_anything_but_reinforce_is_refused_at_commit_too(paths, monkeypatch, kind, target):
    prepared = rv.prepare_still_true(reader(paths), 3, "Ops Wiki", GOOD)
    before = dump(paths["workspace"])
    monkeypatch.setattr(memory, "decide", forced(kind, target))
    outcome = rv.commit_still_true(writer(), prepared)
    assert outcome.status == rv.UNEXPECTED_DECISION and not outcome.saved
    assert dump(paths["workspace"]) == before


# ---------------- concurrency and safety (24-30) ----------------

def evidence(paths, memory_id=3) -> int:
    return count(paths["workspace"], "SELECT COUNT(*) FROM evidence WHERE memory_id = ?", memory_id)


def test_two_confirmations_at_once_save_one(paths, monkeypatch):
    a_prep = rv.prepare_still_true(reader(paths), 3, "Ops Wiki", GOOD)
    b_prep = rv.prepare_still_true(reader(paths), 3, "SRE Lead", GOOD)
    start = evidence(paths)
    gate = Gate(monkeypatch, preview_module, "ingest")                 # A pauses inside its locked commit
    a, b = Worker(lambda: rv.commit_still_true(writer(), a_prep)), Worker(lambda: rv.commit_still_true(writer(), b_prep))
    a.start()
    assert gate.entered.wait(5)
    b.start()
    assert blocked(b)
    gate.release.set()
    a.finish(), b.finish()
    assert a.error is None and b.error is None
    assert a.result.status == rv.CONFIRMED and b.result.status == rv.STALE and not b.result.saved
    assert evidence(paths) == start + 1


def test_a_replacement_saved_first_makes_the_confirmation_stale(paths):
    prepared = rv.prepare_still_true(reader(paths), 3, "Ops Wiki", GOOD)
    with state.write_connection(state.DEPENDENCY_WORKSPACE) as c:
        note(c, "On 2026-03-03, App Ledger migrated to Python 3.12 in production.")
    before = dump(paths["workspace"])
    outcome = rv.commit_still_true(writer(), prepared)
    assert outcome.status == rv.STALE and dump(paths["workspace"]) == before
    assert count(paths["workspace"], "SELECT COUNT(*) FROM memories WHERE id = 3 AND status = 'historical'") == 1


def test_a_replacement_during_the_confirmation_waits_for_it(paths, monkeypatch):
    prepared = rv.prepare_still_true(reader(paths), 3, "Ops Wiki", GOOD)
    gate = Gate(monkeypatch, preview_module, "ingest")

    def replace():
        with state.write_connection(state.DEPENDENCY_WORKSPACE) as c:
            return note(c, "On 2026-03-03, App Ledger migrated to Python 3.12 in production.")
    a, b = Worker(lambda: rv.commit_still_true(writer(), prepared)), Worker(replace)
    a.start()
    assert gate.entered.wait(5)
    b.start()
    assert blocked(b)
    gate.release.set()
    a.finish(), b.finish()
    assert a.result.status == rv.CONFIRMED and b.error is None
    assert [(o.decision.decision, o.decision.target_id) for o in b.result.outcomes] == [("REPLACE", 3)]
    assert count(paths["workspace"], "SELECT COUNT(*) FROM memories WHERE id = 3 AND status = 'historical'") == 1


@pytest.mark.parametrize("change", [
    "On 2026-04-01, Server Orion migrated to Python 3.13 in production.",     # another upstream change
    "App Atlas uses Python 3.11 in staging.",                                 # any other save
])
def test_any_save_after_the_preview_makes_it_stale(paths, change):
    prepared = rv.prepare_still_true(reader(paths), 3, "Ops Wiki", GOOD)
    with state.write_connection(state.DEPENDENCY_WORKSPACE) as c:
        note(c, change, date="2026-04-02")
    before = dump(paths["workspace"])
    outcome = rv.commit_still_true(writer(), prepared)
    assert outcome.status == rv.STALE and not outcome.saved and dump(paths["workspace"]) == before
    assert 3 in flagged(paths)


def broken(*args, **kwargs):
    raise sqlite3.OperationalError("disk I/O error")


def test_a_failure_while_re_previewing_writes_nothing_at_all(paths, monkeypatch):
    prepared = rv.prepare_still_true(reader(paths), 3, "Ops Wiki", GOOD)
    before = dump(paths["workspace"])
    monkeypatch.setattr(memory, "_history", broken)                  # fails in the fresh preview (a copy)
    outcome = rv.commit_still_true(writer(), prepared)
    assert outcome.status == rv.FAILED and not outcome.saved and dump(paths["workspace"]) == before


def test_a_database_failure_during_the_save_saves_nothing_and_says_so(paths, monkeypatch):
    prepared = rv.prepare_still_true(reader(paths), 3, "Ops Wiki", GOOD)
    tables = ("memories", "evidence", "decisions", "memory_history", "sources")
    before = {t: count(paths["workspace"], f"SELECT COUNT(*) FROM {t}") for t in tables}
    observations = count(paths["workspace"], "SELECT COUNT(*) FROM observations")
    real_commit = rv.commit

    def failing_commit(conn, result):                                # fails inside the real transaction
        monkeypatch.setattr(memory, "_history", broken)
        return real_commit(conn, result)
    monkeypatch.setattr(rv, "commit", failing_commit)
    opened, real_connect = [], db.connect
    monkeypatch.setattr(db, "connect", lambda path=None: opened.append(real_connect(path)) or opened[-1])
    outcome = rv.commit_still_true(writer(), prepared)
    assert len(opened) == 1                                             # the dedicated write connection...
    with pytest.raises(sqlite3.ProgrammingError):
        opened[0].execute("SELECT 1")                                   # ...is closed
    assert outcome.status == rv.FAILED and not outcome.saved and "Nothing was saved" in outcome.message
    assert "rolled back completely" in outcome.message
    assert {t: count(paths["workspace"], f"SELECT COUNT(*) FROM {t}") for t in tables} == before
    assert count(paths["workspace"], "SELECT COUNT(*) FROM observations WHERE extraction_method = 'failed'") == 0
    assert count(paths["workspace"], "SELECT COUNT(*) FROM observations") == observations   # rolled back whole
    assert 3 in flagged(paths)
    assert integrity(paths["workspace"]) == ("ok", [])
    assert state.WRITE_LOCK.acquire(blocking=False)                    # the lock was released
    state.WRITE_LOCK.release()


def test_a_programming_error_is_not_hidden(paths, monkeypatch):
    prepared = rv.prepare_still_true(reader(paths), 3, "Ops Wiki", GOOD)
    monkeypatch.setattr(memory, "_history", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("a real bug")))
    with pytest.raises(RuntimeError, match="a real bug"):
        rv.commit_still_true(writer(), prepared)


def test_a_duplicate_submission_is_saved_once(paths):
    prepared = rv.prepare_still_true(reader(paths), 3, "Ops Wiki", GOOD)
    start = evidence(paths)
    first = rv.commit_still_true(writer(), prepared)
    before = dump(paths["workspace"])
    second = rv.commit_still_true(writer(), prepared)
    assert first.ok and second.status == rv.STALE and not second.saved
    assert evidence(paths) == start + 1 and dump(paths["workspace"]) == before


def test_a_memory_confirmed_in_the_meantime_is_refused_as_no_longer_flagged(paths):
    first = rv.prepare_still_true(reader(paths), 3, "Ops Wiki", GOOD)
    assert rv.commit_still_true(writer(), first).ok
    assert "does not need revalidation" in refused(paths, rv.NOT_ELIGIBLE, 3, source="SRE Lead")


# ---------------- workspace isolation (31-33) ----------------

def test_only_the_dependency_workspace_is_written(paths):
    before = {name: hashlib.sha256(path.read_bytes()).hexdigest() for name, path in paths.items()}
    _, outcome = confirm(paths, 3, "Ops Wiki")
    assert outcome.ok
    after = {name: hashlib.sha256(path.read_bytes()).hexdigest() for name, path in paths.items()}
    assert after["mine"] == before["mine"] and after["sandbox"] == before["sandbox"]
    assert after["workspace"] != before["workspace"]
    assert {n: state.get_conn(str(p)).total_changes for n, p in paths.items()} == {"mine": 0, "sandbox": 0, "workspace": 0}


def test_the_backend_does_not_import_streamlit():
    source = (config.ROOT / "memorymesh" / "revalidation.py").read_text(encoding="utf-8")
    assert "streamlit" not in source and "from ui" not in source and "import ui" not in source


# ---------------- other processes: one SQLite write transaction (BEGIN IMMEDIATE) ----------------
# A writer outside this app is not bound by the app's WRITE_LOCK. It is simulated deterministically with its own
# sqlite3 connection, as another process would open (its own busy timeout, no shared state), writing at chosen
# moments: before the commit starts, in the window between the commit's first checks and SQLite's write
# reservation, and while the reservation is held.

def external(paths, timeout=10.0):
    c = sqlite3.connect(str(paths["workspace"]), timeout=timeout, check_same_thread=False)
    c.row_factory = sqlite3.Row
    c.execute("PRAGMA foreign_keys = ON")
    return c


def integrity(path) -> tuple:
    c = sqlite3.connect(str(path))
    try:
        return c.execute("PRAGMA integrity_check").fetchone()[0], c.execute("PRAGMA foreign_key_check").fetchall()
    finally:
        c.close()


def lock_free() -> bool:
    if not state.WRITE_LOCK.acquire(blocking=False):
        return False
    state.WRITE_LOCK.release()
    return True


def confirm_elsewhere(c):            # another tool records a confirmation of M3 the ordinary way
    note(c, "App Ledger uses Python 3.11 in production.", "Platform Team", "verified", "2026-03-10")


def replace_target(c):               # M3 becomes historical
    note(c, "On 2026-03-03, App Ledger migrated to Python 3.12 in production.")


def upstream_change(c):              # a competing upstream change: Server Orion moves again
    note(c, "On 2026-04-01, Server Orion migrated to Python 3.13 in production.", date="2026-04-02")


def human_confirmation(c):           # a reviewer's confirming decision only: no memory, source or observation
    with c:                          # row changes, so the state token cannot see it; the flag recheck must
        c.execute("INSERT INTO decisions (observation_id, memory_id, related_memory_id, decision, sub_type, "
                  "explanation, decided_by, created_at) VALUES (NULL, 3, 3, 'COEXIST', 'human_keep_both', "
                  "'kept by a reviewer elsewhere', 'human', ?)", (db.now_iso(),))


EXTERNAL = {"confirmed elsewhere": (confirm_elsewhere, rv.STALE), "made historical": (replace_target, rv.STALE),
            "upstream change": (upstream_change, rv.STALE), "human confirmation": (human_confirmation, rv.NOT_ELIGIBLE)}


def ours(paths) -> int:              # rows this confirmation would add: its observation from Ops Wiki
    return count(paths["workspace"], "SELECT COUNT(*) FROM observations o JOIN sources s ON s.id = o.source_id "
                                     "WHERE s.name = 'Ops Wiki' AND o.text LIKE 'Still true:%'")


@pytest.mark.parametrize("change", list(EXTERNAL))
def test_an_external_change_before_the_commit_is_refused(paths, change):
    write, status = EXTERNAL[change]
    prepared = rv.prepare_still_true(reader(paths), 3, "Ops Wiki", GOOD)
    c = external(paths)
    write(c)
    c.close()
    before = dump(paths["workspace"])
    outcome = rv.commit_still_true(writer(), prepared)
    assert outcome.status == status and not outcome.saved, (outcome.status, outcome.message)
    assert dump(paths["workspace"]) == before and ours(paths) == 0
    assert integrity(paths["workspace"]) == ("ok", []) and lock_free()


@pytest.mark.parametrize("change", list(EXTERNAL))
def test_an_external_change_just_before_the_write_reservation_is_refused(paths, monkeypatch, change):
    """The window the reservation closes: after the commit's first checks and its fresh preview, before
    BEGIN IMMEDIATE. Everything is checked again inside the transaction."""
    write, status = EXTERNAL[change]
    prepared = rv.prepare_still_true(reader(paths), 3, "Ops Wiki", GOOD)
    real_preview = rv.preview

    def preview_then_external_write(*args, **kwargs):
        result = real_preview(*args, **kwargs)
        c = external(paths)
        try:
            write(c)
        finally:
            c.close()
        return result
    monkeypatch.setattr(rv, "preview", preview_then_external_write)
    outcome = rv.commit_still_true(writer(), prepared)
    assert outcome.status == status and not outcome.saved, (outcome.status, outcome.message)
    assert ours(paths) == 0
    assert count(paths["workspace"], "SELECT COUNT(*) FROM evidence ev JOIN sources s ON s.id = ev.source_id "
                                     "WHERE s.name = 'Ops Wiki' AND ev.memory_id = 3 AND ev.added_at > '2026-06'") == 0
    assert integrity(paths["workspace"]) == ("ok", []) and lock_free()


def test_the_checks_inside_the_reservation_do_not_rely_on_the_state_token(paths, monkeypatch):
    """Defence in depth: if the state token ever missed a change, the memory itself is checked again inside
    the transaction. Simulated by a token check that sees nothing, with M3 made historical in the window."""
    prepared = rv.prepare_still_true(reader(paths), 3, "Ops Wiki", GOOD)
    real_preview = rv.preview
    monkeypatch.setattr(rv, "is_stale", lambda conn, result: False)

    def preview_then_replace(*args, **kwargs):
        result = real_preview(*args, **kwargs)
        c = external(paths)
        try:
            replace_target(c)
        finally:
            c.close()
        return result
    monkeypatch.setattr(rv, "preview", preview_then_replace)
    outcome = rv.commit_still_true(writer(), prepared)
    assert outcome.status == rv.NOT_ELIGIBLE and "historical" in outcome.message and not outcome.saved
    assert ours(paths) == 0 and integrity(paths["workspace"]) == ("ok", [])
    assert count(paths["workspace"], "SELECT COUNT(*) FROM memories WHERE id = 3 AND status = 'historical'") == 1


def test_data_changed_and_changed_back_around_the_fresh_preview_is_refused(paths, monkeypatch):
    """A-B-A: another process changes a source's trust just before the fresh preview reads the data, and
    changes it back right after. The data matches what was prepared again, but not what the fresh preview
    read, so the save is refused inside the reservation."""
    prepared = rv.prepare_still_true(reader(paths), 3, "Ops Wiki", GOOD)
    real_preview = rv.preview

    def set_trust(level):
        c = external(paths)
        with c:
            c.execute("UPDATE sources SET trust_level = ? WHERE name = 'SRE Lead'", (level,))
        c.close()

    def changed_around_the_preview(*args, **kwargs):
        set_trust("verified")
        try:
            return real_preview(*args, **kwargs)
        finally:
            set_trust("normal")
    monkeypatch.setattr(rv, "preview", changed_around_the_preview)
    before = dump(paths["workspace"])
    outcome = rv.commit_still_true(writer(), prepared)
    assert outcome.status == rv.STALE and "while this confirmation was being saved" in outcome.message
    assert dump(paths["workspace"]) == before and lock_free()


def pause_inside_the_transaction(monkeypatch):
    """Pause the commit at the start of the save (inside BEGIN IMMEDIATE, after the checks)."""
    entered, release = threading.Event(), threading.Event()
    real = rv.commit

    def paused(conn, result):
        entered.set()
        assert release.wait(30), "never released"
        return real(conn, result)
    monkeypatch.setattr(rv, "commit", paused)
    return entered, release


def test_an_external_writer_waits_while_the_reservation_is_held(paths, monkeypatch):
    prepared = rv.prepare_still_true(reader(paths), 3, "Ops Wiki", GOOD)
    entered, release = pause_inside_the_transaction(monkeypatch)
    c = external(paths, timeout=30)
    ours_t = Worker(lambda: rv.commit_still_true(writer(), prepared))
    theirs = Worker(lambda: memory.ingest(c, "On 2026-03-03, App Ledger migrated to Python 3.12 in production.",
                                          "SRE Lead", "normal", "2026-03-04", mode="rules"))
    ours_t.start()
    assert entered.wait(10)
    assert count(paths["workspace"], "SELECT COUNT(*) FROM memories") == 8      # others can still read
    theirs.start()
    assert blocked(theirs)                                                      # but cannot write
    release.set()
    ours_t.finish(), theirs.finish()
    c.close()
    assert ours_t.error is None and theirs.error is None
    assert ours_t.result.status == rv.CONFIRMED and ours_t.result.saved
    # the order the writes were committed in (wall-clock times would include our post-commit trace): the
    # other writer's first insert waited for our COMMIT, so its rows come after ours
    assert theirs.result.observation_id > ours_t.result.observation_id
    assert [(o.decision.decision, o.decision.target_id) for o in theirs.result.outcomes] == [("REPLACE", 3)]
    # in that order: the confirmation (evidence on M3 at its time), then the replacement
    assert count(paths["workspace"], "SELECT COUNT(*) FROM evidence WHERE memory_id = 3 AND observation_id = ?",
                 ours_t.result.observation_id) == 1
    assert count(paths["workspace"], "SELECT COUNT(*) FROM memories WHERE id = 3 AND status = 'historical'") == 1
    assert integrity(paths["workspace"]) == ("ok", []) and lock_free()


def test_an_external_writer_that_cannot_wait_fails_and_the_confirmation_stands(paths, monkeypatch):
    prepared = rv.prepare_still_true(reader(paths), 3, "Ops Wiki", GOOD)
    entered, release = pause_inside_the_transaction(monkeypatch)
    ours_t = Worker(lambda: rv.commit_still_true(writer(), prepared))
    ours_t.start()
    assert entered.wait(10)
    c = external(paths, timeout=0.2)
    with pytest.raises(sqlite3.OperationalError, match="locked"):
        replace_target(c)
    c.close()
    release.set()
    ours_t.finish()
    assert ours_t.result.status == rv.CONFIRMED and 3 not in flagged(paths)
    assert count(paths["workspace"], "SELECT COUNT(*) FROM memories WHERE id = 3 AND status = 'active'") == 1
    assert integrity(paths["workspace"]) == ("ok", []) and lock_free()


def test_another_process_already_writing_makes_it_fail_with_nothing_saved(paths):
    prepared = rv.prepare_still_true(reader(paths), 3, "Ops Wiki", GOOD)
    c = external(paths)
    c.execute("BEGIN IMMEDIATE")                   # another process holds SQLite's write reservation throughout
    try:
        before = dump(paths["workspace"])
        outcome = rv.commit_still_true(writer(), prepared)
    finally:
        c.rollback()
        c.close()
    assert outcome.status == rv.FAILED and not outcome.saved and "Nothing was saved" in outcome.message
    assert "locked" in outcome.message
    assert dump(paths["workspace"]) == before and integrity(paths["workspace"]) == ("ok", []) and lock_free()


# ---------------- the engine's actual outcome decides commit or rollback ----------------

@pytest.mark.parametrize("kind, target", [(("REVIEW", "conflict"), 3), (("REPLACE", "supersede"), 3),
                                          (("COEXIST", "multi_value"), None), (("MODIFY", "reinforce"), 2),
                                          (("MODIFY", "refine"), 3), (("REJECT", "low_credibility"), None)])
def test_an_unexpected_outcome_at_the_save_is_rolled_back(paths, monkeypatch, kind, target):
    """The fresh preview says reinforce; the real save then decides otherwise (forced here): nothing of it may
    stay: no observation, evidence, decision, history, memory or source."""
    prepared = rv.prepare_still_true(reader(paths), 3, "Ops Wiki", GOOD)
    before = dump(paths["workspace"])
    real_decide, calls = memory.decide, []

    def decide(*args, **kwargs):          # 1st call: the fresh preview (a copy); 2nd: the real save
        calls.append(1)
        return real_decide(*args, **kwargs) if len(calls) == 1 else forced(kind, target)(*args, **kwargs)
    monkeypatch.setattr(memory, "decide", decide)
    opened, real_connect = [], db.connect
    monkeypatch.setattr(db, "connect", lambda path=None: opened.append(real_connect(path)) or opened[-1])
    outcome = rv.commit_still_true(writer(), prepared)
    assert len(calls) == 2
    assert outcome.status == rv.UNEXPECTED_DECISION and not outcome.saved and not outcome.ok
    assert "rolled back" in outcome.message and f"{kind[0]}/{kind[1]}" in outcome.message
    assert dump(paths["workspace"]) == before
    assert integrity(paths["workspace"]) == ("ok", []) and lock_free()
    assert len(opened) == 1
    with pytest.raises(sqlite3.ProgrammingError):
        opened[0].execute("SELECT 1")                                   # the dedicated connection is closed


def test_the_save_code_cannot_commit_or_copy_inside_the_transaction(paths, monkeypatch):
    prepared = rv.prepare_still_true(reader(paths), 3, "Ops Wiki", GOOD)
    before = dump(paths["workspace"])
    real = rv.commit

    def commits_early(conn, result):
        report = real(conn, result)
        conn.commit()                                                   # a helper trying to commit for itself
        return report
    monkeypatch.setattr(rv, "commit", commits_early)
    with pytest.raises(RuntimeError, match="Only commit_still_true commits"):
        rv.commit_still_true(writer(), prepared)
    assert dump(paths["workspace"]) == before and lock_free()
    with pytest.raises(RuntimeError, match="No copy"):
        rv._OneTransaction(reader(paths)).backup(sqlite3.connect(":memory:"))


def test_with_blocks_through_the_adapter_behave_as_on_a_plain_connection(tmp_path):
    """Each 'with conn:' block becomes a savepoint: a block that fails is undone and the code carries on, as
    with a plain connection, but nothing is committed until the owner commits."""
    def run(conn, commit_outer):
        with conn:
            conn.execute("INSERT INTO t VALUES ('kept')")
        try:
            with conn:
                conn.execute("INSERT INTO t VALUES ('undone')")
                raise ValueError("a block that fails")
        except ValueError:
            pass
        with conn:
            with conn:
                conn.execute("INSERT INTO t VALUES ('nested')")
        commit_outer()

    plain_path, adapted_path = tmp_path / "plain.db", tmp_path / "adapted.db"
    rows = {}
    for path in (plain_path, adapted_path):
        c = sqlite3.connect(str(path))
        c.execute("CREATE TABLE t (x TEXT)")
        c.commit()
        if path == plain_path:
            run(c, lambda: None)
        else:
            c.execute("BEGIN IMMEDIATE")
            adapted = rv._OneTransaction(c)
            run(adapted, lambda: None)
            other = sqlite3.connect(str(path), timeout=0.1)
            assert other.execute("SELECT COUNT(*) FROM t").fetchone()[0] == 0      # nothing committed yet
            other.close()
            assert c.in_transaction
            c.commit()
        rows[path.stem] = sorted(r[0] for r in c.execute("SELECT x FROM t"))
        c.close()
    assert rows["plain"] == rows["adapted"] == ["kept", "nested"]


def test_success_releases_the_lock_and_leaves_no_transaction_open(paths):
    _, outcome = confirm(paths, 3, "Ops Wiki")
    assert outcome.ok and lock_free() and integrity(paths["workspace"]) == ("ok", [])
    c = external(paths, timeout=0.2)                                    # the reservation was released
    with c:
        c.execute("UPDATE sources SET trust_level = trust_level WHERE name = 'Ops Wiki'")
    c.close()


# ---------------- no network, closed connections ----------------

def test_no_network_is_used_and_every_connection_is_closed(paths, monkeypatch):
    import socket
    opened = []
    real_connect = db.connect

    def spy(path=None):
        conn = real_connect(path)
        opened.append(conn)
        return conn

    def trap(self, *args, **kwargs):
        raise AssertionError(f"network connection attempted: {args}")
    prepared = rv.prepare_still_true(reader(paths), 3, "Ops Wiki", GOOD)
    monkeypatch.setattr(db, "connect", spy)
    monkeypatch.setattr(socket.socket, "connect", trap)
    outcome = rv.commit_still_true(writer(), prepared)
    assert outcome.ok and len(opened) == 1                              # one dedicated write connection
    try:
        opened[0].execute("SELECT 1")
        closed = False
    except sqlite3.ProgrammingError:
        closed = True
    assert closed and integrity(paths["workspace"]) == ("ok", [])
