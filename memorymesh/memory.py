"""The pipeline: text in -> claims -> decision -> database changes.

Every change happens inside one database transaction ("with conn:"). If anything
fails halfway, SQLite undoes the whole step, so memory is never left half-updated.
Nothing is ever deleted: old values change status and the change is written to
memory_history.
"""
import logging
import sqlite3
from dataclasses import dataclass, field
from typing import Optional

from . import db
from .engine import decide
from .extractor import extract, CLAIM_METHODS
from .models import Claim, Decision
from .normalize import attribute_kind, entity_key, value_key

logger = logging.getLogger(__name__)

# One note is a few sentences. The limit keeps notes reviewable and bounds what is sent to the AI;
# longer text should be split into separate notes. Counted after trimming spaces at both ends.
MAX_NOTE_CHARS = 2000


def note_length_error(text: str) -> Optional[str]:
    """The message for a note that is too long, or None when its length is fine."""
    length = len((text or "").strip())
    if length <= MAX_NOTE_CHARS:
        return None
    return (f"This note is {length:,} characters long; the limit is {MAX_NOTE_CHARS:,}. "
            "Split it into shorter notes.")


def _record_save_failure(conn, observation_id: int, exc: Exception) -> None:
    error = f"Saving to memory failed ({type(exc).__name__}: {exc}). No memory was changed."
    try:
        with conn:
            conn.execute("UPDATE observations SET extraction_method = 'failed', extraction_error = ? WHERE id = ?",
                         (error, observation_id))
    except sqlite3.Error:
        # The database is still failing: the text stays stored without a status
        logger.exception("Could not record the failed save on observation %s", observation_id)


@dataclass
class ClaimOutcome:
    claim: Claim
    decision: Decision
    memory_id: Optional[int]
    decision_id: int


@dataclass
class IngestReport:
    observation_id: Optional[int]
    method: str
    outcomes: list = field(default_factory=list)
    warning: Optional[str] = None
    error: Optional[str] = None


def _active(conn, entity_id: int, attribute: str) -> list:
    return conn.execute(db.MEMORY_SELECT + " WHERE m.entity_id = ? AND m.attribute = ? AND m.status = 'active'",
                        (entity_id, attribute)).fetchall()


def _insert_memory(conn, entity_id, claim: Claim, status, observation, source, valid_to=None) -> int:
    cur = conn.execute(
        """INSERT INTO memories (entity_id, attribute, value, scope, claim_type, valid_from,
               valid_from_approx, valid_to, status, observation_id, source_id, recorded_at)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (entity_id, claim.attribute, claim.value, claim.scope, claim.claim_type, claim.valid_from,
         int(claim.valid_from_approx), valid_to, status, observation["id"], source["id"],
         observation["observed_at"]))
    memory_id = cur.lastrowid
    conn.execute("INSERT INTO evidence (memory_id, source_id, observation_id, added_at) VALUES (?, ?, ?, ?)",
                 (memory_id, source["id"], observation["id"], observation["observed_at"]))
    return memory_id


def _history(conn, memory_id, decision_id, change, field_name=None, old=None, new=None, at=None):
    conn.execute(
        """INSERT INTO memory_history (memory_id, decision_id, change, field, old_value, new_value, changed_at)
           VALUES (?, ?, ?, ?, ?, ?, ?)""",
        (memory_id, decision_id, change, field_name, old, new, at or db.now_iso()))


def _record_decision(conn, observation_id, memory_id, related_id, decision: Decision, by="rules") -> int:
    cur = conn.execute(
        """INSERT INTO decisions (observation_id, memory_id, related_memory_id, decision, sub_type,
               explanation, decided_by, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
        (observation_id, memory_id, related_id, decision.decision, decision.sub_type,
         decision.explanation, by, db.now_iso()))
    return cur.lastrowid


def apply_decision(conn, decision: Decision, claim: Claim, entity_id: int, observation, source) -> ClaimOutcome:
    """Write one decision to the database. Call inside 'with conn:'."""
    at = observation["observed_at"]
    target = db.get_memory(conn, decision.target_id) if decision.target_id else None
    memory_id = None
    start_unknown = False
    kind = decision.decision, decision.sub_type

    if kind == ("COEXIST", "historical"):
        memory_id = _insert_memory(conn, entity_id, claim, "historical", observation, source,
                                   valid_to=decision.valid_to or target["valid_from"])
    elif kind == ("COEXIST", "historical_split"):
        # The past period of the target now ends where the new value starts
        memory_id = _insert_memory(conn, entity_id, claim, "historical", observation, source,
                                   valid_to=decision.valid_to)
        conn.execute("UPDATE memories SET valid_to = ? WHERE id = ?", (claim.valid_from, target["id"]))
    elif decision.decision == "COEXIST":
        memory_id = _insert_memory(conn, entity_id, claim, "active", observation, source)
    elif kind == ("MODIFY", "reinforce"):
        memory_id = target["id"]
        conn.execute("INSERT OR IGNORE INTO evidence (memory_id, source_id, observation_id, added_at) "
                     "VALUES (?, ?, ?, ?)", (memory_id, source["id"], observation["id"], at))
    elif kind == ("MODIFY", "date_correction"):
        memory_id = target["id"]
        old_date = target["valid_from"]
        conn.execute("UPDATE memories SET valid_from = ?, valid_from_approx = 0 WHERE id = ?",
                     (claim.valid_from, memory_id))
        conn.execute("INSERT OR IGNORE INTO evidence (memory_id, source_id, observation_id, added_at) "
                     "VALUES (?, ?, ?, ?)", (memory_id, source["id"], observation["id"], at))
        # The value before it ended on the old date; it now ends on the corrected date
        before = conn.execute(
            "SELECT id, valid_from, valid_from_approx FROM memories WHERE entity_id = ? AND attribute = ? "
            "AND scope = ? AND status = 'historical' AND valid_to = ?",
            (entity_id, target["attribute"], target["scope"], old_date)).fetchall()
    elif kind == ("MODIFY", "refine"):
        new_claim = Claim(**{**claim.__dict__, "valid_from": target["valid_from"],
                             "valid_from_approx": bool(target["valid_from_approx"])})
        memory_id = _insert_memory(conn, entity_id, new_claim, "active", observation, source)
        conn.execute("UPDATE memories SET status = 'historical', superseded_at = ? WHERE id = ?",
                     (at, target["id"]))
    elif kind == ("REPLACE", "supersede"):
        memory_id = _insert_memory(conn, entity_id, claim, "active", observation, source)
        conn.execute("UPDATE memories SET status = 'historical', valid_to = ?, superseded_at = ? WHERE id = ?",
                     (claim.valid_from, at, target["id"]))
        # An estimated start after the written change date was wrong: the real start is unknown.
        # Keeping it would give a period that ends before it starts; no date is invented instead.
        start_unknown = bool(target["valid_from_approx"] and target["valid_from"] and claim.valid_from
                             and claim.valid_from < target["valid_from"])
        if start_unknown:
            conn.execute("UPDATE memories SET valid_from = NULL WHERE id = ?", (target["id"],))
    elif kind == ("REPLACE", "correction"):
        start = target["valid_from"] if claim.valid_from_approx else claim.valid_from
        new_claim = Claim(**{**claim.__dict__, "valid_from": start,
                             "valid_from_approx": claim.valid_from_approx and bool(target["valid_from_approx"])})
        memory_id = _insert_memory(conn, entity_id, new_claim, "active", observation, source)
        conn.execute("UPDATE memories SET status = 'corrected', superseded_at = ? WHERE id = ?",
                     (at, target["id"]))
    elif decision.decision == "REJECT":
        memory_id = _insert_memory(conn, entity_id, claim, "rejected", observation, source)
    elif decision.decision == "REVIEW":
        memory_id = _insert_memory(conn, entity_id, claim, "pending_review", observation, source)
    else:
        raise ValueError(f"Unknown decision {kind}")

    decision_id = _record_decision(conn, observation["id"], memory_id, decision.target_id, decision)

    # History entries so the timeline can explain every change
    if kind == ("MODIFY", "reinforce"):
        _history(conn, memory_id, decision_id, "reinforced", "source", None, source["name"], at)
    elif kind == ("MODIFY", "date_correction"):
        _history(conn, memory_id, decision_id, "date_corrected", "valid_from", old_date, claim.valid_from, at)
        for row in before:
            conn.execute("UPDATE memories SET valid_to = ? WHERE id = ?", (claim.valid_from, row["id"]))
            _history(conn, row["id"], decision_id, "date_corrected", "valid_to", old_date, claim.valid_from, at)
            # Same rule as REPLACE/supersede: an estimated start on or after the new end date was
            # wrong, so the real start is unknown. (The engine sends exact starts like this to REVIEW.)
            if row["valid_from_approx"] and row["valid_from"] and row["valid_from"] >= claim.valid_from:
                conn.execute("UPDATE memories SET valid_from = NULL WHERE id = ?", (row["id"],))
                _history(conn, row["id"], decision_id, "start_unknown", "valid_from",
                         row["valid_from"], None, at)
    else:
        status_word = {"REJECT": "rejected", "REVIEW": "sent_to_review"}.get(decision.decision, "created")
        _history(conn, memory_id, decision_id, status_word, "value", None, claim.value, at)
        if target is not None and decision.decision in ("REPLACE", "MODIFY"):
            change = {"supersede": "superseded", "correction": "corrected", "refine": "refined"}[decision.sub_type]
            _history(conn, target["id"], decision_id, change, "status", "active",
                     "corrected" if decision.sub_type == "correction" else "historical", at)
        if kind == ("REPLACE", "supersede") and start_unknown:
            _history(conn, target["id"], decision_id, "start_unknown", "valid_from",
                     target["valid_from"], None, at)
        if kind == ("COEXIST", "historical_split"):
            _history(conn, target["id"], decision_id, "split", "valid_to",
                     target["valid_to"], claim.valid_from, at)

    return ClaimOutcome(claim, decision, memory_id, decision_id)


def ingest(conn, text: str, source_name: str = "Me", trust_level: str = "normal",
           observed_at: str = None, mode: str = None, demo_claims: list = None,
           claims_method: str = "demo", signal_text: str = None) -> IngestReport:
    """Store a piece of text and decide what each fact in it does to memory.
    Structured claims (demo_claims) are recorded with `claims_method`: 'demo' or 'structured'.
    signal_text ('structured' claims only): the person's own words, read for signals instead of `text`
    (see extractor.finalize_claim); `text` is still what is stored as the observation."""
    if claims_method not in CLAIM_METHODS:          # a programming error: refused before anything is stored
        raise ValueError(f"Unknown method for structured claims: {claims_method!r}")
    if signal_text is not None and (demo_claims is None or claims_method != "structured"):
        raise ValueError("signal_text is only for structured claims (claims_method='structured').")
    text = (text or "").strip()
    if not text:
        return IngestReport(None, "failed", error="Please enter some text.")
    too_long = note_length_error(text)
    if too_long:                                    # refused before anything is stored or sent to the AI
        return IngestReport(None, "failed", error=too_long)
    observed_at = observed_at or db.now_iso()
    if len(observed_at) == 10:
        observed_at += "T09:00:00"

    with conn:
        source = db.get_or_create_source(conn, source_name, trust_level)
        cur = conn.execute("INSERT INTO observations (text, source_id, observed_at) VALUES (?, ?, ?)",
                           (text, source["id"], observed_at))
        observation = conn.execute("SELECT * FROM observations WHERE id = ?", (cur.lastrowid,)).fetchone()

    try:
        result = extract(text, observed_at[:10], db.entity_names(conn), conn=conn, mode=mode,
                         demo_claims=demo_claims, claims_method=claims_method, signal_text=signal_text)
    except Exception as exc:
        # Safety net for a bug in extraction: record the failure on the observation (never leave it
        # looking unprocessed), log the traceback, and report the error. Memory is not touched.
        error = f"Extraction failed unexpectedly ({type(exc).__name__}: {exc})."
        logger.exception("Extraction failed for observation %s", observation["id"])
        with conn:
            conn.execute("UPDATE observations SET extraction_method = 'failed', extraction_error = ? WHERE id = ?",
                         (error, observation["id"]))
        return IngestReport(observation["id"], "failed", error=error)
    report = IngestReport(observation["id"], result.method, warning=result.warning, error=result.error)

    try:
        with conn:
            conn.execute("UPDATE observations SET extraction_method = ?, extraction_error = ? WHERE id = ?",
                         (result.method, result.error, observation["id"]))
            if result.error:
                return report   # Nothing is changed in memory when extraction fails

            for claim in result.claims:
                key = entity_key(claim.entity)
                entity = db.get_or_create_entity(conn, claim.entity, key or "it")
                claim.entity = entity["name"]
                active = _active(conn, entity["id"], claim.attribute)
                same_scope = [r for r in active if r["scope"] == claim.scope]
                other_scopes = [r for r in active if r["scope"] != claim.scope]
                others = conn.execute(
                    "SELECT 1 FROM memories WHERE attribute = ? AND entity_id != ? AND status = 'active' LIMIT 1",
                    (claim.attribute, entity["id"])).fetchone() is not None
                history = conn.execute(
                    db.MEMORY_SELECT + " WHERE m.entity_id = ? AND m.attribute = ? AND m.scope = ? "
                    "AND m.status = 'historical'", (entity["id"], claim.attribute, claim.scope)).fetchall()
                decision = decide(claim, source["trust_level"], same_scope, other_scopes, others, history)
                report.outcomes.append(apply_decision(conn, decision, claim, entity["id"], observation, source))
    except Exception as exc:
        # The memory step above runs in one transaction, which SQLite has rolled back: no memory,
        # entity or decision from this text was kept. Mark the stored text as failed (never leave it
        # looking unprocessed), then let the caller report the failure.
        _record_save_failure(conn, observation["id"], exc)
        raise
    return report


# ---------------- Human review (Conflict Centre) ----------------

REVIEW_CHOICES = {
    "accept_new": "Accept the new claim (it replaces the current value)",
    "keep_existing": "Keep the current value (reject the new claim)",
    "keep_both": "Keep both (they are both true)",
    "end_current": "End the current value (the text says it is no longer true)",
}


def open_reviews(conn) -> list:
    return conn.execute(
        db.MEMORY_SELECT + " WHERE m.status = 'pending_review' ORDER BY m.recorded_at").fetchall()


def review_context(conn, memory_id: int):
    """The decision that sent this memory to review, and the memory it conflicts with."""
    decision = conn.execute(
        "SELECT * FROM decisions WHERE memory_id = ? AND decision = 'REVIEW' ORDER BY id DESC LIMIT 1",
        (memory_id,)).fetchone()
    related = db.get_memory(conn, decision["related_memory_id"]) if decision and decision["related_memory_id"] else None
    return decision, related


class UnsafeReviewAction(ValueError):
    """The chosen review action would break the timeline. Nothing was changed."""


def _check_review_is_safe(conn, pending, related, choice: str, review_type: str = "") -> None:
    """Refuse accept_new / keep_both if the result would have a period that ends before it
    starts, overlap a past period, (accept_new) leave two current values in one scope or end
    a value in another scope, or store a value the text says is NOT true. Refuse end_current
    unless it ends exactly the value the text denies.

    Only reads the database. Raises UnsafeReviewAction with a reason the reviewer can act on.
    """
    if choice not in ("accept_new", "keep_both", "end_current"):
        return
    label = {"accept_new": "Accept new", "keep_both": "Keep both", "end_current": "End the current value"}[choice]
    start = pending["valid_from"]
    what = f"M{pending['id']} ({pending['value']}, from {start})"
    advice = " Nothing was changed. Choose 'Keep existing', or add the information again with the correct dates."
    replaced = related if choice == "accept_new" else None

    # H2. A negated claim ("is not running 3.12") must never be stored as a true value
    negated = review_type == "negated"
    if negated and choice in ("accept_new", "keep_both"):
        raise UnsafeReviewAction(
            f"{label} is not safe: the text says '{pending['value']}' is NOT true, so accepting it would store "
            f"'{pending['value']}' as true. Choose 'End the current value' if the current value has stopped "
            "being true, or 'Keep existing'. Nothing was changed.")
    if choice == "end_current":
        if not negated:
            raise UnsafeReviewAction(
                f"{label} is only for claims that say a value is no longer true; this claim does not. "
                "Nothing was changed.")
        if (related is None or related["status"] != "active" or related["scope"] != pending["scope"]
                or value_key(related["attribute"], related["value"]) != value_key(pending["attribute"], pending["value"])):
            raise UnsafeReviewAction(
                f"{label} is not safe: '{pending['value']}' is not the current value for {pending['scope']}, so "
                "there is nothing matching to end. Nothing was changed. Choose 'Keep existing'.")
        if not (start and related["valid_from"] and start > related["valid_from"]):
            raise UnsafeReviewAction(
                f"{label} is not safe: M{related['id']} ({related['value']}) started {related['valid_from'] or 'on an '
                'unknown date'}, so it cannot end on {start}. Nothing was changed. Choose 'Keep existing'.")
        return

    # H1. Accept new must not end a value that belongs to another scope (e.g. the claim names no
    # environment but the value it was compared with is production)
    if replaced is not None and replaced["scope"] != pending["scope"]:
        raise UnsafeReviewAction(
            f"{label} is not safe: M{replaced['id']} ({replaced['value']}) is the value for '{replaced['scope']}', "
            f"but the claim is for '{pending['scope']}'. Accepting it would end the '{replaced['scope']}' value. "
            f"Nothing was changed. Choose 'Keep both' to store the claim for '{pending['scope']}' without changing "
            f"'{replaced['scope']}', 'Keep existing', or add the information again naming the environment.")

    # 1. The value being replaced would end before it started
    if replaced is not None and start and replaced["valid_from"] and start < replaced["valid_from"]:
        raise UnsafeReviewAction(
            f"{label} is not safe: M{replaced['id']} ({replaced['value']}) started {replaced['valid_from']}, so it "
            f"cannot end on {start}, when {what} would start.{advice}")

    # 2. The new current value would start inside a past period of the same entity and scope
    past = conn.execute(
        db.MEMORY_SELECT + " WHERE m.entity_id = ? AND m.attribute = ? AND m.scope = ? AND m.status = 'historical'"
        " AND m.valid_to IS NOT NULL AND m.valid_to > ? ORDER BY m.valid_to",
        (pending["entity_id"], pending["attribute"], pending["scope"], start)).fetchall()
    if past:
        p = past[0]
        raise UnsafeReviewAction(
            f"{label} is not safe: {what} would overlap the past period of M{p['id']} ({p['value']}, "
            f"valid {p['valid_from'] or 'unknown start'} to {p['valid_to']}).{advice}")

    # 3. Accept new replaces the current value: no other current value may remain in this scope
    if choice == "accept_new" and attribute_kind(pending["attribute"]) != "multi":
        others = [r for r in conn.execute(
            db.MEMORY_SELECT + " WHERE m.entity_id = ? AND m.attribute = ? AND m.scope = ? AND m.status = 'active'",
            (pending["entity_id"], pending["attribute"], pending["scope"])).fetchall()
            if replaced is None or r["id"] != replaced["id"]]
        if others:
            o = others[0]
            raise UnsafeReviewAction(
                f"{label} is not safe: M{o['id']} ({o['value']}) is the current value for this scope and would "
                f"not be replaced, so there would be two current values.{advice}")


def resolve_review(conn, memory_id: int, choice: str, note: str = "") -> Decision:
    """Apply a human decision to a pending memory.

    Raises UnsafeReviewAction (before anything is written) if the choice would break the timeline.
    """
    pending = db.get_memory(conn, memory_id)
    if pending is None or pending["status"] != "pending_review":
        raise ValueError("This item is not waiting for review.")
    if choice not in REVIEW_CHOICES:
        raise ValueError(f"Unknown choice: {choice}")
    review, related = review_context(conn, memory_id)
    if related is not None and related["status"] != "active":
        related = None
    _check_review_is_safe(conn, pending, related, choice, review["sub_type"] if review else "")
    at = db.now_iso()
    note = f" Reviewer note: {note}" if note.strip() else ""

    with conn:
        if choice == "accept_new":
            if related is not None:
                conn.execute("UPDATE memories SET status = 'historical', valid_to = ?, superseded_at = ? WHERE id = ?",
                             (pending["valid_from"], at, related["id"]))
                decision = Decision("REPLACE", "human_accept", related["id"],
                                    f"A reviewer accepted M{memory_id} ({pending['value']}). It replaces "
                                    f"M{related['id']} ({related['value']}), which becomes historical.{note}")
            else:
                decision = Decision("COEXIST", "human_accept", None,
                                    f"A reviewer accepted M{memory_id} ({pending['value']}).{note}")
            conn.execute("UPDATE memories SET status = 'active' WHERE id = ?", (memory_id,))
        elif choice == "keep_existing":
            conn.execute("UPDATE memories SET status = 'rejected', superseded_at = ? WHERE id = ?", (at, memory_id))
            decision = Decision("REJECT", "human_reject", related["id"] if related else None,
                                f"A reviewer rejected M{memory_id} ({pending['value']}); "
                                f"current memory is unchanged.{note}")
        elif choice == "keep_both":
            conn.execute("UPDATE memories SET status = 'active' WHERE id = ?", (memory_id,))
            decision = Decision("COEXIST", "human_keep_both", related["id"] if related else None,
                                f"A reviewer decided M{memory_id} ({pending['value']}) and the current value "
                                f"are both true.{note}")
        elif choice == "end_current":
            # The text says the current value is no longer true: end it, store nothing new.
            # The negated claim itself is never made active (its value is the one it denies).
            estimated = " (an estimate: the day the text was received)" if pending["valid_from_approx"] else ""
            conn.execute("UPDATE memories SET status = 'historical', valid_to = ?, superseded_at = ? WHERE id = ?",
                         (pending["valid_from"], at, related["id"]))
            conn.execute("UPDATE memories SET status = 'rejected', superseded_at = ? WHERE id = ?", (at, memory_id))
            decision = Decision("MODIFY", "human_end", related["id"],
                                f"A reviewer confirmed M{memory_id}: '{pending['value']}' is no longer true. "
                                f"M{related['id']} ({related['value']}) becomes historical, true until "
                                f"{pending['valid_from']}{estimated}. No new value is stored.{note}")
        else:
            raise ValueError(f"Unknown choice: {choice}")

        decision_id = _record_decision(conn, pending["observation_id"], memory_id, decision.target_id,
                                       decision, by="human")
        _history(conn, memory_id, decision_id, f"review_{choice}", "status", "pending_review",
                 "rejected" if choice in ("keep_existing", "end_current") else "active", at)
        if choice in ("accept_new", "end_current") and related is not None:
            _history(conn, related["id"], decision_id, "superseded" if choice == "accept_new" else "ended",
                     "status", "active", "historical", at)
        if choice == "end_current":
            _history(conn, related["id"], decision_id, "ended", "valid_to", None, pending["valid_from"], at)
    return decision
