"""'Review later': deferring the revalidation of a flagged memory, without deciding anything about it
(Stage 4D-4).

A deferral is a note about a flag, never a revalidation. It is stored only in the review_deferrals table
(schema migration 1); no memory, evidence, decision, history, source, observation or entity row is written,
so the trace, the flags, the counts and the confidence of every memory are exactly what they were. A deferred
memory still needs revalidation and still counts as such; "Still true" and "It changed" stay available on it.

Two events, append-only (the database refuses UPDATE and DELETE on the table):
  deferred   memory M, the flag structure it covers (fingerprint + canonical JSON), an optional reason, an
             optional review-after date, and three watermarks: MAX(id) of memory_history, evidence and
             decisions when it was written;
  reopened   ends one deferral ("Review now"): it only removes the 'review later' mark. It never confirms,
             changes or rejects anything.

The fingerprint (FINGERPRINT_VERSION 1)
  For memory M, from one trace() of the database:
    each flag (Impact) of M becomes the component
      {"change": the memory_history.id of the upstream change (the 'status' row active -> historical/corrected
                 that upstream_changes() read; stable and never reused),
       "upstream": the memory that stopped being current, "successor": the memory that took over (or null),
       "kind": superseded | refined | corrected | ended,
       "links": the dependency memory ids followed, upstream first}
    payload = {"v": 1, "memory": M, "flags": the components, sorted and without duplicates}
    flags   = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    fingerprint = sha256(flags).hexdigest()
  Reason texts, dates written in reasons, entity names and display order are not part of it.

When a deferral is active
  It is the latest 'deferred' row of M, no 'reopened' row names it, and all of:
    1. M is still current (status 'active');
    2. M is still flagged, and its fingerprint now equals the stored one (a cleared flag, a new reason or any
       other change of the flag structure makes it inactive);
    3. no relevant event was recorded after the deferral (rows with an id above its watermarks):
         - any memory_history row of M itself; any evidence row of M; any decision naming M;
         - a memory_history 'status' row of a memory that can feed M's flags: a memory of an entity upstream
           of M's (over every dependency link ever recorded, current or not) whose attribute is a dependency
           attribute or an attribute such a link watches;
         - any memory_history row of a dependency memory of such an entity (a link added, ended or changed).
  Every table read by rule 3 is append-only and its ids only grow, so once a relevant event exists it exists
  forever: an inactive deferral can never become active again, even if the flags later return to exactly the
  structure it covered. Only the latest deferral of a memory is ever considered; a new deferral is a new row.

Writes (defer_review, reopen_review) follow the established pattern: open_writer() (state.write_connection:
WRITE_LOCK and a dedicated connection), BEGIN IMMEDIATE, every check again inside the transaction (eligibility,
fingerprint as shown, active deferral or not), one INSERT, the insert verified, then COMMIT; anything else is
rolled back. No preview or decision engine is involved: a deferral claims nothing about the world.

Available only on a database at schema version >= 1 that has the table. Nothing here migrates: on a version-0
database every write is refused (UNAVAILABLE) before anything is written, and reads return nothing.
Workspace-independent; the UI offers it only in the Dependency workspace.
"""
import hashlib
import json
import re
import sqlite3
import unicodedata
from collections import defaultdict, deque
from dataclasses import dataclass
from datetime import date
from typing import Callable, Optional

from . import db, schema
from .dependency_impact import trace
from .normalize import entity_key, is_dependency_attribute, upstream_attribute

# Outcome statuses
DEFERRED = "deferred"
REOPENED = "reopened"
UNAVAILABLE = "unavailable"                   # the database has no review_deferrals table (schema version 0)
NOT_ELIGIBLE = "not_eligible"                 # unknown, not current, or not flagged
ALREADY_DEFERRED = "already_deferred"         # an active deferral already covers it
NOT_DEFERRED = "not_deferred"                 # nothing active to reopen (reopened already, or no longer valid)
INVALID_REASON = "invalid_reason"
INVALID_DATE = "invalid_date"
STALE = "stale"                               # the flags changed after they were shown
FAILED = "failed"                             # the database failed: nothing was saved (rolled back)

# States of a memory's latest deferral (deferral_status)
NONE, ACTIVE, INACTIVE, ENDED = "none", "active", "inactive", "reopened"

TABLE = schema.REVIEW_DEFERRALS
REQUIRED_VERSION = 1
FINGERPRINT_VERSION = 1
MAX_REASON_CHARS = 500


class ReviewLaterRefused(Exception):
    def __init__(self, status: str, message: str):
        super().__init__(message)
        self.status, self.message = status, message


def _refuse(status: str, message: str):
    raise ReviewLaterRefused(status, message)


# ---------------- availability (reads only) ----------------

def available(conn) -> bool:
    """True when this database has the review_deferrals table (schema migration 1). Reads only."""
    if schema.version(conn) < REQUIRED_VERSION:
        return False
    return conn.execute("SELECT COUNT(*) FROM sqlite_master WHERE type = 'table' AND name = ?",
                        (TABLE,)).fetchone()[0] == 1


def unavailable_message(conn) -> str:
    return (f"'Review later' is not available for this database: it is at schema version {schema.version(conn)}, "
            f"and the feature needs version {REQUIRED_VERSION}. MemoryMesh never migrates an existing database "
            "by itself; to use it, create a migrated copy with scripts/migrate.py copy and open that copy. "
            "Nothing was written.")


# ---------------- the fingerprint ----------------

@dataclass(frozen=True)
class FlagState:
    """The flag structure of one memory, as covered by a deferral."""
    memory_id: int
    flags: str                    # canonical JSON
    fingerprint: str              # sha256 of flags

    @property
    def components(self) -> list:
        return json.loads(self.flags)["flags"]


def _change_history_ids(conn, changes: list) -> dict:
    """{id(change): memory_history.id} for the changes of one trace (upstream_changes() reads exactly these
    rows, one change per row, in this order). Checked pair by pair; a mismatch is a programming error."""
    rows = conn.execute(
        "SELECT h.id, h.memory_id, h.changed_at FROM memory_history h JOIN memories m ON m.id = h.memory_id "
        "JOIN entities e ON e.id = m.entity_id "
        "WHERE h.field = 'status' AND h.old_value = 'active' AND h.new_value IN ('historical', 'corrected') "
        "ORDER BY h.changed_at, h.id").fetchall()
    if len(rows) != len(changes) or any((r["memory_id"], r["changed_at"]) != (c.memory_id, c.changed_at)
                                        for r, c in zip(rows, changes)):
        raise RuntimeError("The upstream changes could not be matched to their history records.")
    return {id(c): r["id"] for r, c in zip(rows, changes)}


def _state(memory_id: int, impacts: list, history_ids: dict) -> FlagState:
    components = {(history_ids[id(i.change)], i.change.memory_id, i.change.new_memory_id, i.change.change,
                   tuple(i.dependency_ids)) for i in impacts}
    payload = {"v": FINGERPRINT_VERSION, "memory": memory_id,
               "flags": [{"change": h, "upstream": u, "successor": s, "kind": k, "links": list(links)}
                         for h, u, s, k, links in sorted(components, key=lambda c: (c[0], c[4], c[1]))]}
    flags = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return FlagState(memory_id, flags, hashlib.sha256(flags.encode("utf-8")).hexdigest())


def flag_states(conn, result=None) -> dict:
    """{memory_id: FlagState} for every flagged memory. `result`: a trace(conn) already made on this same
    connection and state (the page passes its own), else one is made. Reads only."""
    result = trace(conn) if result is None else result
    by_memory = defaultdict(list)
    for impact in result.impacts:
        by_memory[impact.memory_id].append(impact)
    if not by_memory:
        return {}
    history_ids = _change_history_ids(conn, result.changes)
    return {m: _state(m, impacts, history_ids) for m, impacts in by_memory.items()}


def flag_state(conn, memory_id: int, result=None) -> Optional[FlagState]:
    """The memory's flag structure now, or None if it is not flagged. Reads only."""
    return flag_states(conn, result).get(memory_id)


# ---------------- deferral status (reads only) ----------------

@dataclass(frozen=True)
class DeferralStatus:
    memory_id: int
    state: str                            # NONE | ACTIVE | INACTIVE | ENDED (of the latest deferral)
    deferral_id: Optional[int] = None
    created_at: Optional[str] = None
    reason: Optional[str] = None
    review_after: Optional[str] = None
    fingerprint: Optional[str] = None
    why: tuple = ()                       # INACTIVE: why it no longer applies
    reopened_at: Optional[str] = None

    @property
    def active(self) -> bool:
        return self.state == ACTIVE

    def due(self, today: str) -> bool:
        return bool(self.active and self.review_after and self.review_after <= today)


def _upstream_closure(conn, entity_id: int) -> tuple:
    """(entities, watched): every entity M's entity depends on, directly or not, over every dependency link
    ever recorded (any status), plus M's entity; and every attribute such a link watches."""
    keys = {r["key"]: r["id"] for r in conn.execute("SELECT id, key FROM entities")}
    depends_on = defaultdict(set)
    watched_by = defaultdict(set)
    for r in conn.execute("SELECT entity_id, attribute, value FROM memories"):
        if not is_dependency_attribute(r["attribute"]):
            continue
        upstream = keys.get(entity_key(str(r["value"]).strip(" .")))
        if upstream is not None and upstream != r["entity_id"]:
            depends_on[r["entity_id"]].add(upstream)
            watched_by[r["entity_id"]].add(upstream_attribute(r["attribute"]))
    seen, queue = {entity_id}, deque([entity_id])
    watched = set()
    while queue:
        current = queue.popleft()
        watched |= watched_by[current]
        for upstream in depends_on[current] - seen:
            seen.add(upstream)
            queue.append(upstream)
    return seen, watched


def _events_since(conn, row, memory) -> tuple:
    """Why the deferral `row` no longer applies because of something recorded after it (rule 3)."""
    found = []
    memory_id = row["memory_id"]
    if conn.execute("SELECT 1 FROM evidence WHERE memory_id = ? AND id > ? LIMIT 1",
                    (memory_id, row["evidence_mark"])).fetchone():
        found.append("new evidence was recorded for it")
    if conn.execute("SELECT 1 FROM decisions WHERE (memory_id = ? OR related_memory_id = ?) AND id > ? LIMIT 1",
                    (memory_id, memory_id, row["decision_mark"])).fetchone():
        found.append("a decision about it was recorded")
    later = conn.execute(
        "SELECT h.memory_id, h.field, m.entity_id, m.attribute FROM memory_history h "
        "JOIN memories m ON m.id = h.memory_id WHERE h.id > ? ORDER BY h.id", (row["history_mark"],)).fetchall()
    if later:
        entities, watched = _upstream_closure(conn, memory["entity_id"])
        for h in later:
            if h["memory_id"] == memory_id:
                found.append("its own record changed")
            elif h["entity_id"] in entities and is_dependency_attribute(h["attribute"]):
                found.append("a dependency link on its path changed")
            elif h["entity_id"] in entities and h["field"] == "status" and h["attribute"] in watched:
                found.append("a value it depends on changed")
    return tuple(dict.fromkeys(found))


def deferral_status(conn, memory_id: int, state: Optional[FlagState] = None, *, flagged: bool = None) -> DeferralStatus:
    """The memory's latest deferral and whether it applies now. `state`: the memory's FlagState from
    flag_states() (None = not flagged); pass flagged=False/True with it when already known, else it is
    worked out here. Reads only; on a version-0 database the answer is always NONE."""
    if not available(conn):
        return DeferralStatus(memory_id, NONE)
    row = conn.execute(f"SELECT * FROM {TABLE} WHERE memory_id = ? AND event = 'deferred' ORDER BY id DESC LIMIT 1",
                       (memory_id,)).fetchone()
    if row is None:
        return DeferralStatus(memory_id, NONE)
    base = dict(memory_id=memory_id, deferral_id=row["id"], created_at=row["created_at"], reason=row["reason"],
                review_after=row["review_after"], fingerprint=row["fingerprint"])
    ended = conn.execute(f"SELECT created_at FROM {TABLE} WHERE deferral_id = ?", (row["id"],)).fetchone()
    if ended is not None:
        return DeferralStatus(state=ENDED, reopened_at=ended["created_at"], **base)
    if flagged is None and state is None:
        state = flag_state(conn, memory_id)
    memory = conn.execute("SELECT id, entity_id, status FROM memories WHERE id = ?", (memory_id,)).fetchone()
    why = []
    if memory is None or memory["status"] != "active":
        why.append("it is no longer the current value")
    elif state is None:
        why.append("it no longer needs revalidation (its flag was cleared)")
    elif state.fingerprint != row["fingerprint"]:
        why.append("what flags it has changed since it was deferred")
    if memory is not None:
        why += [w for w in _events_since(conn, row, memory) if w not in why]
    if why:
        return DeferralStatus(state=INACTIVE, why=tuple(why), **base)
    return DeferralStatus(state=ACTIVE, **base)


def history(conn, memory_id: int) -> list:
    """Every deferral event of the memory, oldest first (the audit trail). Reads only."""
    if not available(conn):
        return []
    return [dict(r) for r in conn.execute(f"SELECT * FROM {TABLE} WHERE memory_id = ? ORDER BY id", (memory_id,))]


# ---------------- checks ----------------

def check_reason(reason) -> Optional[str]:
    """The reason, trimmed, or None when empty. Optional; refuses over-long text and control characters
    (line breaks and tabs are allowed)."""
    if reason is None:
        return None
    if not isinstance(reason, str):
        _refuse(INVALID_REASON, "The reason must be text.")
    text = "\n".join(re.sub(r"[ \t]+", " ", line).strip() for line in reason.strip().splitlines()).strip()
    if not text:
        return None
    if len(text) > MAX_REASON_CHARS:
        _refuse(INVALID_REASON, f"The reason is {len(text):,} characters long; the limit is {MAX_REASON_CHARS}.")
    if any(unicodedata.category(ch).startswith("C") and ch not in "\n" for ch in text):
        _refuse(INVALID_REASON, "The reason contains a control character. Write it as plain text.")
    return text


def check_review_after(value, now: str) -> Optional[str]:
    """'YYYY-MM-DD' or None. Optional; must be a real date, today or later."""
    if value in (None, ""):
        return None
    if isinstance(value, date):
        value = value.isoformat()
    if not isinstance(value, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value.strip()):
        _refuse(INVALID_DATE, f"{value!r} is not a date (YYYY-MM-DD).")
    value = value.strip()
    try:
        date.fromisoformat(value)
    except ValueError:
        _refuse(INVALID_DATE, f"{value} is not a real date.")
    if value < now[:10]:
        _refuse(INVALID_DATE, f"{value} is in the past. A review-after date must be today or later.")
    return value


# ---------------- writes ----------------

@dataclass
class ReviewLaterOutcome:
    status: str
    message: str
    memory_id: Optional[int] = None
    saved: bool = False                   # True only after the transaction committed
    deferral_id: Optional[int] = None     # the deferral created, or the one reopened
    event_id: Optional[int] = None        # the row written
    at: Optional[str] = None
    reason: Optional[str] = None
    review_after: Optional[str] = None

    @property
    def ok(self) -> bool:
        return self.status in (DEFERRED, REOPENED)


def _marks(conn) -> tuple:
    return tuple(conn.execute(f"SELECT COALESCE(MAX(id), 0) FROM {t}").fetchone()[0]
                 for t in ("memory_history", "evidence", "decisions"))


def _flagged_now(conn, memory_id: int) -> FlagState:
    memory = conn.execute("SELECT status FROM memories WHERE id = ?", (memory_id,)).fetchone()
    if memory is None:
        _refuse(NOT_ELIGIBLE, f"There is no memory M{memory_id}.")
    if memory["status"] != "active":
        _refuse(NOT_ELIGIBLE, f"M{memory_id} is no longer current, so there is nothing to review later.")
    state = flag_state(conn, memory_id)
    if state is None:
        _refuse(NOT_ELIGIBLE, f"M{memory_id} does not need revalidation now, so there is nothing to review later.")
    return state


def _write(open_writer: Callable, memory_id, work) -> ReviewLaterOutcome:
    """open_writer(), BEGIN IMMEDIATE, work(conn) -> (outcome, inserted row id), the insert verified, COMMIT;
    anything else rolled back."""
    def refused(status, message):
        return ReviewLaterOutcome(status, message, memory_id=memory_id)

    if not isinstance(memory_id, int) or isinstance(memory_id, bool):
        return refused(NOT_ELIGIBLE, f"{memory_id!r} is not a memory id.")
    try:
        with open_writer() as writer:
            if writer.in_transaction:          # never fold someone else's unfinished transaction into this one
                return refused(FAILED, "The write connection already has an unfinished transaction. Nothing was "
                                       "saved.")
            if not available(writer):
                return refused(UNAVAILABLE, unavailable_message(writer))
            writer.execute("BEGIN IMMEDIATE")
            try:
                before = writer.total_changes
                outcome = work(writer)
                row = writer.execute(f"SELECT * FROM {TABLE} WHERE id = ?", (outcome.event_id,)).fetchone()
                if writer.total_changes - before != 1 or row is None or row["memory_id"] != memory_id:
                    writer.rollback()
                    return refused(FAILED, "The record was not written as expected. It was rolled back: nothing "
                                           "was saved.")
                writer.commit()
            finally:
                if writer.in_transaction:
                    writer.rollback()
            outcome.saved = True
            return outcome
    except ReviewLaterRefused as exc:
        return refused(exc.status, exc.message)
    except sqlite3.Error as exc:
        return refused(FAILED, f"Nothing was saved: the database failed ({exc}). It was rolled back completely.")


def defer_review(open_writer: Callable, memory_id: int, expected_fingerprint: str, reason=None,
                 review_after=None) -> ReviewLaterOutcome:
    """Mark a flagged memory 'review later'. expected_fingerprint: the flag structure the person saw
    (FlagState.fingerprint). Writes one 'deferred' row, or nothing."""
    now = db.now_iso()
    try:
        text = check_reason(reason)
        after = check_review_after(review_after, now)
    except ReviewLaterRefused as exc:
        return ReviewLaterOutcome(exc.status, exc.message, memory_id=memory_id)

    def work(conn):
        state = _flagged_now(conn, memory_id)
        if state.fingerprint != expected_fingerprint:
            _refuse(STALE, f"What flags M{memory_id} changed after it was shown. Nothing was saved; look at it "
                           "again.")
        current = deferral_status(conn, memory_id, state, flagged=True)
        if current.active:
            _refuse(ALREADY_DEFERRED, f"M{memory_id} is already marked 'review later' (since "
                                      f"{str(current.created_at).replace('T', ' ')}). Nothing was saved.")
        history_mark, evidence_mark, decision_mark = _marks(conn)
        cursor = conn.execute(
            f"INSERT INTO {TABLE} (memory_id, event, deferral_id, fingerprint, flags, reason, review_after, "
            "history_mark, evidence_mark, decision_mark, created_at) VALUES (?, 'deferred', NULL, ?, ?, ?, ?, ?, ?, "
            "?, ?)", (memory_id, state.fingerprint, state.flags, text, after, history_mark, evidence_mark,
                      decision_mark, now))
        return ReviewLaterOutcome(DEFERRED, f"M{memory_id} is marked 'review later'. It still needs revalidation; "
                                            "nothing about it was changed.", memory_id, False, cursor.lastrowid,
                                  cursor.lastrowid, now, text, after)
    return _write(open_writer, memory_id, work)


def reopen_review(open_writer: Callable, memory_id: int, deferral_id: int) -> ReviewLaterOutcome:
    """'Review now': end an active deferral. Writes one 'reopened' row, or nothing. Never confirms anything."""
    now = db.now_iso()

    def work(conn):
        current = deferral_status(conn, memory_id)
        if not current.active or current.deferral_id != deferral_id:
            _refuse(NOT_DEFERRED, f"M{memory_id} is not marked 'review later' by that deferral any more "
                                  "(it was reopened, or it no longer applies). Nothing was saved.")
        history_mark, evidence_mark, decision_mark = _marks(conn)
        cursor = conn.execute(
            f"INSERT INTO {TABLE} (memory_id, event, deferral_id, fingerprint, flags, reason, review_after, "
            "history_mark, evidence_mark, decision_mark, created_at) "
            f"SELECT memory_id, 'reopened', id, fingerprint, flags, NULL, NULL, ?, ?, ?, ? FROM {TABLE} WHERE id = ?",
            (history_mark, evidence_mark, decision_mark, now, deferral_id))
        return ReviewLaterOutcome(REOPENED, f"M{memory_id} is no longer marked 'review later'. It still needs "
                                            "revalidation: confirm it with 'Still true' or record a change with "
                                            "'It changed'. Nothing was confirmed.", memory_id, False, deferral_id,
                                  cursor.lastrowid, now)
    return _write(open_writer, memory_id, work)
