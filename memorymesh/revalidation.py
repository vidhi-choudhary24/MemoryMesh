"""Revalidation actions: confirming that a memory flagged for revalidation is still true (Stage 4D-1).

"Still true" is an ordinary, explicit restatement of the memory, saved through the existing pipeline:
a structured claim with the memory's own entity, attribute, value and scope, from a named source, with the
person's explanation as the words read for signals (dependency_form uses the same arrangement). The decision
engine must answer MODIFY/reinforce on exactly that memory; anything else is refused. The result is what any
restatement records: an observation (the words and the source), an evidence row on the memory, a MODIFY/
reinforce decision and a 'reinforced' history row. dependency_impact.trace() then counts it with its existing
rule (evidence from a source that is not unverified, at or after the change). No new decision type, status
or table: nothing about flags is stored; a fresh trace decides whether the memory is still flagged.

Two steps, no Streamlit here:
  prepare_still_true(conn, ...)  reads only (the shared read connection is fine): checks the memory, the
                                 source and the explanation, previews the save, and refuses with
                                 StillTrueRefused unless the preview is exactly MODIFY/reinforce on that memory.
  commit_still_true(open_writer, prepared)
                                 open_writer() is the app's write helper (ui.state.write_connection for the
                                 store): it holds the app write lock and gives a dedicated connection. Inside
                                 it, the save is previewed again at the current time; then, inside one SQLite
                                 write transaction (BEGIN IMMEDIATE, so no other process can write meanwhile),
                                 every check is made again, the save is made, and it is committed only if the
                                 engine recorded exactly MODIFY/reinforce on the memory; otherwise it is all
                                 rolled back. Returns StillTrueOutcome; success only after the commit, and 'no
                                 longer flagged' only if a fresh trace says so.

Time: always the moment of the commit (db.now_iso()). No date can be passed in, so a confirmation can never be
backdated or dated in the future, and a memory flagged by a change dated after now is refused (a confirmation
made now could not cover it).
"""
import hashlib
import re
import sqlite3
from dataclasses import dataclass, field
from typing import Callable, Optional

from . import db, signals
from .dependency_impact import assess_memories, trace
from .memory import MAX_NOTE_CHARS
from .normalize import attribute_kind, attribute_label, is_dependency_attribute
from .preview import PreviewResult, StalePreview, commit, is_stale, preview

# Outcome statuses
CONFIRMED = "confirmed"
NOT_ELIGIBLE = "not_eligible"                 # unknown, not current, not flagged, a link, or flagged by a future change
UNTRUSTED_SOURCE = "untrusted_source"         # no source, an unverified source, or a new source without a trust level
INVALID_EXPLANATION = "invalid_explanation"   # empty, too short, too long, or not a plain statement that it is true
STALE = "stale"                               # memory changed after the preview, or the prepared request was altered
UNEXPECTED_DECISION = "unexpected_decision"   # the engine would not reinforce exactly this memory
FAILED = "failed"                             # the database failed: nothing was saved (rolled back)

EXPECTED_DECISION = ("MODIFY", "reinforce")
TRUSTED_LEVELS = ("verified", "normal")       # the existing levels a source may have to confirm
MIN_EXPLANATION_WORDS = 3
MAX_EXPLANATION_CHARS = 1000


class StillTrueRefused(Exception):
    """The confirmation cannot be made. Nothing was written."""

    def __init__(self, status: str, message: str):
        super().__init__(message)
        self.status, self.message = status, message


@dataclass(frozen=True)
class StillTruePreview:
    """A checked, previewed confirmation, ready for commit_still_true(). Frozen; also fingerprinted."""
    memory_id: int
    entity: str
    attribute: str
    value: str
    scope: str
    source: str
    trust: str                      # the stored trust of an existing source, or the level chosen for a new one
    new_source: bool
    explanation: str
    reasons: tuple                  # the revalidation reasons this confirmation answers (all of them)
    latest_change: str              # the most recent change that flags it (a confirmation must be at or after it)
    previewed_at: str               # when the preview was made; the commit uses the time of the commit
    support_label: Optional[str]    # the memory's support label now
    decision: str                   # e.g. 'MODIFY/reinforce'
    decision_explanation: str
    result: PreviewResult = field(repr=False, compare=False)
    digest: str = field(default="", repr=False, compare=False)


@dataclass
class StillTrueOutcome:
    status: str
    message: str
    memory_id: Optional[int] = None
    saved: bool = False                   # True only after the transaction committed
    confirmed_at: Optional[str] = None
    source: Optional[str] = None
    trust: Optional[str] = None
    explanation: Optional[str] = None
    decision: Optional[str] = None        # the decision actually recorded, e.g. 'MODIFY/reinforce'
    decision_id: Optional[int] = None
    observation_id: Optional[int] = None
    support_label: Optional[str] = None   # after the save
    still_flagged: Optional[bool] = None  # from a fresh trace after the save
    remaining_reasons: list = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return self.status == CONFIRMED


# ---------------- checks (read only) ----------------

def _refuse(status: str, message: str):
    raise StillTrueRefused(status, message)


def _memory(conn, memory_id):
    if not isinstance(memory_id, int) or isinstance(memory_id, bool):
        _refuse(NOT_ELIGIBLE, f"{memory_id!r} is not a memory id.")
    row = db.get_memory(conn, memory_id)
    if row is None:
        _refuse(NOT_ELIGIBLE, f"There is no memory M{memory_id}.")
    if row["status"] != "active":
        _refuse(NOT_ELIGIBLE, f"M{memory_id} is not a current memory (it is {row['status'].replace('_', ' ')}); "
                              "only a current memory can be confirmed.")
    if is_dependency_attribute(row["attribute"]) or attribute_kind(row["attribute"]) == "event":
        kind = "dependency link" if is_dependency_attribute(row["attribute"]) else "one-off event"
        _refuse(NOT_ELIGIBLE, f"M{memory_id} is a {kind}; links and events are never flagged for revalidation, "
                              "so there is nothing to confirm.")
    return row


def _flags(conn, memory_id: int, now: str) -> list:
    impacts = [i for i in trace(conn).impacts if i.memory_id == memory_id]
    if not impacts:
        _refuse(NOT_ELIGIBLE, f"M{memory_id} does not need revalidation now, so there is nothing to confirm.")
    future = [i for i in impacts if i.change.changed_at > now]
    if future:
        _refuse(NOT_ELIGIBLE, f"M{memory_id} is flagged by a change recorded for {future[0].change.changed_at}, which "
                              "is later than now. A confirmation is always made at the current time, so it could "
                              "not cover that change. Nothing was saved.")
    return impacts


def _source(conn, name: str, trust_level: Optional[str]) -> tuple:
    """(name, trust, new). The stored trust of an existing source always wins and is never changed."""
    name = (name or "").strip()
    if not name:
        _refuse(UNTRUSTED_SOURCE, "Say who confirms it: a source name is required.")
    row = conn.execute("SELECT trust_level FROM sources WHERE name = ?", (name,)).fetchone()
    if row is not None:
        if row["trust_level"] not in TRUSTED_LEVELS:
            _refuse(UNTRUSTED_SOURCE, f"'{name}' is an {row['trust_level']} source. A confirmation from it would not "
                                      "count, and its trust level is never changed here. Name a source that is "
                                      "verified or normal.")
        return name, row["trust_level"], False
    if trust_level not in TRUSTED_LEVELS:
        _refuse(UNTRUSTED_SOURCE, f"'{name}' is a new source: choose its trust level, verified or normal "
                                  "(an unverified source cannot confirm a memory).")
    return name, trust_level, True


def check_explanation(explanation: str) -> str:
    """The explanation, trimmed, if it plainly says the value was checked and is still true. Refuses
    (INVALID_EXPLANATION) empty or very short text, and wording that is uncertain, negative, describes a change
    or correction, or contains instructions (MemoryMesh's existing signal patterns)."""
    text = re.sub(r"\s+", " ", explanation or "").strip()
    if not text:
        _refuse(INVALID_EXPLANATION, "Explain how you know it is still true (what you checked).")
    if len(re.findall(r"[A-Za-z0-9]+", text)) < MIN_EXPLANATION_WORDS:
        _refuse(INVALID_EXPLANATION, f"The explanation is too short: say what you checked (at least "
                                     f"{MIN_EXPLANATION_WORDS} words).")
    if len(text) > MAX_EXPLANATION_CHARS:
        _refuse(INVALID_EXPLANATION, f"The explanation is {len(text):,} characters; the limit is "
                                     f"{MAX_EXPLANATION_CHARS:,}.")
    found = [(signals.find_uncertainty(text), "sounds uncertain"),
             (re.search(signals.NEGATION_WORDS, text.lower()), "contains a negation"),
             (signals.find_change(text), "describes a change"),
             (signals.find_correction(text), "describes a correction"),
             (signals.find_injection(text), "contains instruction-like text")]
    for match, problem in found:
        if match:
            word = match.group(0) if hasattr(match, "group") else match
            _refuse(INVALID_EXPLANATION, f"The explanation {problem} ('{word}'). 'Still true' needs a plain "
                                         "statement that you checked and the value is still correct. If it is "
                                         "not, or you are unsure, do not confirm it.")
    return text


def _note(row, explanation: str) -> str:
    where = "" if row["scope"] == "general" else f" ({row['scope']})"
    return (f"Still true: {row['entity_name']}'s {attribute_label(row['attribute'])}{where} is {row['value']}. "
            f"{explanation}")


def _claim(row) -> list:
    return [{"entity": row["entity_name"], "attribute": row["attribute"], "value": row["value"],
             "scope": row["scope"], "valid_from": None, "claim_type": "statement"}]


def _expected(result: PreviewResult, memory_id: int) -> str:
    """'' if the preview is exactly one MODIFY/reinforce on memory_id, else what is wrong."""
    if result.status != "ok" or result.error:
        return f"the save could not be previewed ({result.error or 'nothing found'})"
    got = [(d.decision, d.sub_type, d.memory_id) for d in result.decisions]
    if got != [(*EXPECTED_DECISION, memory_id)]:
        shown = ", ".join(f"{d}/{s} on M{m}" for d, s, m in got) or "no decision"
        return f"MemoryMesh would record {shown}, not a confirmation of M{memory_id}"
    return ""


def _digest(p: StillTruePreview) -> str:
    fields = (p.memory_id, p.entity, p.attribute, p.value, p.scope, p.source, p.trust, p.new_source,
              p.explanation, p.result.state_token, p.result.text, p.result.source_name, p.result.trust_level)
    return hashlib.sha256(repr(fields).encode("utf-8")).hexdigest()


def _support(conn, memory_id: int) -> Optional[str]:
    assessment = assess_memories(conn, [memory_id]).get(memory_id)
    return assessment.label if assessment else None


# ---------------- step 1: prepare (reads only) ----------------

def prepare_still_true(conn, memory_id: int, source_name: str, explanation: str,
                       trust_level: Optional[str] = None) -> StillTruePreview:
    """Check and preview a 'still true' confirmation. Writes nothing. Raises StillTrueRefused.

    trust_level is used only for a source MemoryMesh has not seen (verified or normal); an existing source keeps
    its stored trust level, and an unverified one is refused."""
    text = check_explanation(explanation)
    row = _memory(conn, memory_id)
    now = db.now_iso()
    impacts = _flags(conn, memory_id, now)
    name, trust, new = _source(conn, source_name, trust_level)
    note = _note(row, text)
    if len(note) > MAX_NOTE_CHARS:
        _refuse(INVALID_EXPLANATION, "The explanation is too long to be saved with this memory's description.")
    result = preview(conn, note, name, trust, observed_at=now, claims=_claim(row), signal_text=text)
    problem = _expected(result, memory_id)
    if problem:
        _refuse(UNEXPECTED_DECISION, f"Not confirmed: {problem}. Nothing was saved.")
    decision = result.decisions[0]
    prepared = StillTruePreview(
        memory_id, row["entity_name"], row["attribute"], row["value"], row["scope"], name, trust, new, text,
        tuple(dict.fromkeys(i.reason for i in impacts)), max(i.change.changed_at for i in impacts), now,
        _support(conn, memory_id), f"{decision.decision}/{decision.sub_type}", decision.explanation, result)
    object.__setattr__(prepared, "digest", _digest(prepared))
    return prepared


# ---------------- step 2: commit (one locked operation, one SQLite transaction) ----------------

class _OneTransaction:
    """The dedicated write connection as the existing save code (preview.commit -> memory.ingest) sees it,
    while commit_still_true owns one SQLite transaction around it.

    memory.ingest() commits in stages (each 'with conn:' block commits when it ends). Here each of those blocks
    becomes a SAVEPOINT inside the one transaction: a block that fails is rolled back exactly as before, but
    nothing is committed until commit_still_true has checked the outcome. commit() and rollback() belong to
    commit_still_true alone and are refused here, and so is backup(): copying a database from a connection
    that is inside a write transaction never finishes (CPython keeps retrying), so a preview is never made
    through this view."""

    def __init__(self, conn):
        self._conn, self._depth = conn, 0

    def __getattr__(self, name):
        return getattr(self._conn, name)

    def __enter__(self):
        self._depth += 1
        self._conn.execute(f"SAVEPOINT still_true_{self._depth}")
        return self

    def __exit__(self, exc_type, exc, tb):
        name = f"still_true_{self._depth}"
        self._depth -= 1
        if exc_type is not None:
            self._conn.execute(f"ROLLBACK TO {name}")
        self._conn.execute(f"RELEASE {name}")
        return False

    def commit(self):
        raise RuntimeError("Only commit_still_true commits its transaction.")

    def rollback(self):
        raise RuntimeError("Only commit_still_true rolls back its transaction.")

    def backup(self, *args, **kwargs):
        raise RuntimeError("No copy (preview) can be made inside the confirmation's write transaction.")


def _current(conn, prepared: StillTruePreview, now: str):
    """The memory's row if the data still matches what was prepared and the memory can still be confirmed;
    else StillTrueRefused (STALE, NOT_ELIGIBLE or UNTRUSTED_SOURCE)."""
    if is_stale(conn, prepared.result):
        _refuse(STALE, "Memory changed after this confirmation was previewed (another save, review or upstream "
                       "change). Nothing was saved; preview it again.")
    row = _memory(conn, prepared.memory_id)
    if (row["entity_name"], row["attribute"], row["value"], row["scope"]) != \
            (prepared.entity, prepared.attribute, prepared.value, prepared.scope):
        _refuse(STALE, f"M{prepared.memory_id} no longer says what was previewed. Nothing was saved.")
    _flags(conn, prepared.memory_id, now)
    found = _source(conn, prepared.source, prepared.trust if prepared.new_source else None)
    if found != (prepared.source, prepared.trust, prepared.new_source):
        _refuse(STALE, "The source changed after this confirmation was previewed. Nothing was saved.")
    return row


def commit_still_true(open_writer: Callable, prepared: StillTruePreview) -> StillTrueOutcome:
    """Save a prepared confirmation. Either the exact MODIFY/reinforce on the memory is committed, or nothing
    at all is (no observation, evidence, decision, history or source). Returns a StillTrueOutcome; never
    reports success before the commit.

    Inside open_writer() (the app's write lock and a dedicated connection):
      1. outside any transaction: every check again, then a fresh preview at the time of the commit
         (a preview copies the database, which cannot be done inside a write transaction);
      2. BEGIN IMMEDIATE: SQLite's write reservation. From here no other connection or process can write
         to the database until this transaction ends (they wait, or fail with 'database is locked');
      3. inside it: every check again, and the data must be exactly what both previews read (the state token),
         so the engine decides on the same inputs as the fresh preview;
      4. the save (preview.commit -> memory.ingest, its blocks joined to this transaction);
      5. the engine's actual outcome must be exactly MODIFY/reinforce on the memory: COMMIT; anything else,
         or any error: ROLLBACK;
      6. after the commit: a fresh trace says whether the memory is still flagged."""
    memory_id = getattr(prepared, "memory_id", None)

    def refused(status, message):
        return StillTrueOutcome(status, message, memory_id=memory_id)

    if not isinstance(prepared, StillTruePreview) or prepared.digest != _digest(prepared):
        return refused(STALE, "This confirmation was changed after it was previewed. Nothing was saved; "
                              "preview it again.")
    try:
        with open_writer() as writer:
            if writer.in_transaction:          # never fold someone else's unfinished transaction into this one
                return refused(FAILED, "The write connection already has an unfinished transaction. Nothing "
                                       "was saved.")
            now = db.now_iso()
            row = _current(writer, prepared, now)                                         # 1
            fresh = preview(writer, _note(row, prepared.explanation), prepared.source, prepared.trust,
                            observed_at=now, claims=_claim(row), signal_text=prepared.explanation)
            problem = _expected(fresh, memory_id)
            if problem:
                return refused(UNEXPECTED_DECISION, f"Not confirmed: {problem}. Nothing was saved.")
            writer.execute("BEGIN IMMEDIATE")                                             # 2
            try:
                conn = _OneTransaction(writer)
                _current(conn, prepared, now)                                             # 3
                if is_stale(conn, fresh):
                    _refuse(STALE, "Memory changed while this confirmation was being saved. Nothing was saved; "
                                   "preview it again.")
                report = commit(conn, fresh)                                              # 4
                got = [(o.decision.decision, o.decision.sub_type, o.memory_id) for o in report.outcomes]
                if report.error or got != [(*EXPECTED_DECISION, memory_id)]:              # 5
                    writer.rollback()
                    shown = ", ".join(f"{d}/{s} on M{m}" for d, s, m in got) or "no decision"
                    return refused(UNEXPECTED_DECISION,
                                   f"Not confirmed: MemoryMesh decided {shown}"
                                   f"{' (' + report.error + ')' if report.error else ''}, not a confirmation of "
                                   f"M{memory_id}. It was rolled back: nothing was saved.")
                writer.commit()
            finally:
                if writer.in_transaction:
                    writer.rollback()
            after = trace(writer)                                                         # 6
            remaining = [i.reason for i in after.impacts if i.memory_id == memory_id]
            outcome = StillTrueOutcome(
                CONFIRMED, "", memory_id, True, now, prepared.source, prepared.trust, prepared.explanation,
                ", ".join(f"{d}/{s}" for d, s, _ in got), report.outcomes[0].decision_id, report.observation_id,
                _support(writer, memory_id), bool(remaining), remaining)
            if remaining:
                outcome.message = (f"Confirmed: M{memory_id} has new evidence from {prepared.source} "
                                   f"({prepared.trust}), but it still needs revalidation.")
            else:
                outcome.message = (f"Confirmed: M{memory_id} is still true, according to {prepared.source} "
                                   f"({prepared.trust}) on {now.replace('T', ' ')}. It no longer needs "
                                   "revalidation.")
    except StillTrueRefused as exc:
        return refused(exc.status, exc.message)
    except StalePreview as exc:
        return refused(STALE, f"Nothing was saved. {exc}")
    except sqlite3.Error as exc:
        # The transaction was rolled back whole: nothing from this confirmation is on record
        return refused(FAILED, f"Nothing was saved: the database failed ({exc}). The confirmation was rolled "
                               "back completely; the memory was not changed.")
    return outcome
