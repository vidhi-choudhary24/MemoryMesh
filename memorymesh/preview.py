"""Memory Impact Preview: what would this text do to memory, before anything is saved?

How it works (no second copy of the decision rules):
  1. The live database is copied into a disposable in-memory SQLite database (SQLite backup API).
  2. The real memory.ingest() runs on that copy: same extractor, same checks, same engine.decide().
  3. The memories table is compared before and after; the decisions the engine made are captured.
  4. The copy is closed and discarded. The live database is only read, never written.

commit() then saves the same input for real, but only if the memory state the preview was based on
is unchanged (otherwise the preview is stale and must be refreshed). It reuses the preview's AI reply
through the normal AI cache, so committing never makes a second AI request, and the reply is
validated again by the normal pipeline.

Structured claims (for example a dependency entered in a form, see dependency_form) go through the same
preview and commit: pass `claims` (and `signal_text`, the person's own words, see finalize_claim). They
are recorded with the extraction method 'structured' and checked by the same finalize_claim() and
decision engine.

commit() saves exactly what was previewed: every field of the result that commit() reads (the text,
source, trust, time received, extraction mode and method, status, memory state, the AI replies to reuse,
and any structured claims and signal text) is fingerprinted when the preview is made. A result changed
afterwards is refused before anything is written, for written notes and structured claims alike.
Display-only fields (decisions, warnings, the memories shown) are not part of the fingerprint.
"""
import copy as copy_module
import hashlib
import json
import sqlite3
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Optional

from . import db
from .memory import IngestReport, ingest

# Columns compared to describe what a decision does to a memory
TRACKED_FIELDS = ("status", "value", "scope", "valid_from", "valid_from_approx", "valid_to", "superseded_at")


class StalePreview(Exception):
    """Memory changed after the preview was made: the preview no longer describes what a commit would do."""


@dataclass
class ProposedDecision:
    decision: str
    sub_type: str
    explanation: str
    entity: str
    attribute: str
    scope: str
    value: str
    memory_id: Optional[int]            # the memory this decision would create or change (provisional ID)
    related_memory_id: Optional[int]    # the existing memory it was compared with, if any


@dataclass
class MemoryChange:
    """One existing memory that the update would change, with exactly which fields change."""
    memory_id: int
    entity: str
    attribute: str
    scope: str
    value: str
    before: dict
    after: dict

    @property
    def changed_fields(self) -> list:
        return [f for f in TRACKED_FIELDS if self.before.get(f) != self.after.get(f)]


@dataclass
class PreviewResult:
    status: str                          # "ok" (memory would change or be confirmed) or "failed" (nothing to save)
    text: str
    source_name: str
    trust_level: str
    observed_at: str
    mode: Optional[str]
    method: str                          # how facts were extracted: llm, rules, structured or failed
    state_token: str                     # fingerprint of the memory state the preview was based on
    decisions: list = field(default_factory=list)       # ProposedDecision
    new_memories: list = field(default_factory=list)    # dict rows that would be added
    changed_memories: list = field(default_factory=list)  # MemoryChange
    warning: Optional[str] = None
    error: Optional[str] = None
    _ai_cache_rows: list = field(default_factory=list, repr=False)  # AI replies obtained during the preview
    claims: Optional[list] = None        # structured claims previewed (None for a written note)
    signal_text: Optional[str] = None    # structured claims: the words read for signals (None = the text)
    _input_digest: Optional[str] = field(default=None, repr=False)    # fingerprint of the input when previewed

    @property
    def affected_memory_ids(self) -> list:
        """Existing memories this update would change or is compared with."""
        ids = {c.memory_id for c in self.changed_memories}
        ids |= {d.related_memory_id for d in self.decisions if d.related_memory_id is not None}
        new_ids = {m["id"] for m in self.new_memories}
        return sorted(ids - new_ids)

    @property
    def review_required(self) -> bool:
        """True when the engine would put at least one claim on hold for a human decision."""
        return any(d.decision == "REVIEW" for d in self.decisions)

    @property
    def changes_memory(self) -> bool:
        return bool(self.new_memories or self.changed_memories)


def state_token(conn) -> str:
    """Fingerprint of the memory state: what the decision engine reads (memories, entities, sources)
    plus observations, which every ingest() adds to. Any save after a preview therefore makes the
    preview stale, including saving that same preview a second time."""
    digest = hashlib.sha256()
    for table in ("memories", "entities", "sources", "observations"):
        digest.update(table.encode())
        for row in conn.execute(f"SELECT * FROM {table} ORDER BY id"):
            digest.update(repr(tuple(row)).encode("utf-8"))
    return digest.hexdigest()


@contextmanager
def _disposable_copy(conn):
    """An in-memory copy of the live database. The live connection is only read."""
    copy = sqlite3.connect(":memory:")
    try:
        conn.backup(copy)
        copy.row_factory = sqlite3.Row
        copy.execute("PRAGMA foreign_keys = ON")
        yield copy
    finally:
        copy.close()


def _memories(conn) -> dict:
    return {r["id"]: dict(r) for r in conn.execute(db.MEMORY_SELECT + " ORDER BY m.id")}


# Every PreviewResult field commit() reads. Changing any of them after the preview makes commit() refuse.
COMMIT_FIELDS = ("text", "source_name", "trust_level", "observed_at", "mode", "method", "status", "state_token",
                 "_ai_cache_rows", "claims", "signal_text")


def _input_digest(fields: dict) -> str:
    """Fingerprint of the COMMIT_FIELDS values: what commit() would save, and how."""
    payload = [[name, fields[name]] for name in COMMIT_FIELDS]
    return hashlib.sha256(json.dumps(payload, sort_keys=True, default=repr).encode("utf-8")).hexdigest()


def _digest_of(result) -> str:
    return _input_digest({name: getattr(result, name) for name in COMMIT_FIELDS})


def _structured(claims) -> Optional[list]:
    """A private deep copy of structured claims, so a later change to the caller's list changes nothing."""
    return None if claims is None else copy_module.deepcopy(list(claims))


def preview(conn, text: str, source_name: str = "Me", trust_level: str = "normal",
            observed_at: str = None, mode: str = None, claims: list = None,
            signal_text: str = None) -> PreviewResult:
    """Run the real ingest() on a disposable copy and describe what it would do. Writes nothing.
    With `claims`, those structured claims are previewed instead of reading facts from `text`; the text is
    then the observation they are recorded with (the words shown as their evidence), and `signal_text`
    (if given) the words their signals are read from."""
    claims = _structured(claims)
    if signal_text is not None and claims is None:
        raise ValueError("signal_text is only for structured claims.")
    observed_at = observed_at or db.now_iso()
    if len(observed_at) == 10:
        observed_at += "T09:00:00"          # the same rule ingest() applies, so commit uses the identical time
    token = state_token(conn)
    with _disposable_copy(conn) as copy:
        before = _memories(copy)
        cache_before = {r[0] for r in copy.execute("SELECT key FROM llm_cache")}
        if claims is None:
            report = ingest(copy, text, source_name, trust_level, observed_at=observed_at, mode=mode)
        else:
            report = ingest(copy, text, source_name, trust_level, observed_at=observed_at,
                            demo_claims=_structured(claims), claims_method="structured", signal_text=signal_text)
        after = _memories(copy)
        ai_rows = [tuple(r) for r in copy.execute("SELECT key, response, created_at FROM llm_cache")
                   if r[0] not in cache_before]
        decisions = []
        for outcome in report.outcomes:        # the decision rows the engine wrote in the copy
            row = copy.execute("SELECT * FROM decisions WHERE id = ?", (outcome.decision_id,)).fetchone()
            c = outcome.claim
            decisions.append(ProposedDecision(row["decision"], row["sub_type"], row["explanation"], c.entity,
                                              c.attribute, c.scope, c.value, row["memory_id"],
                                              row["related_memory_id"]))

    result = PreviewResult(status="failed" if report.error else "ok", text=text, source_name=source_name,
                           trust_level=trust_level, observed_at=observed_at, mode=mode, method=report.method,
                           state_token=token, decisions=decisions, warning=report.warning, error=report.error,
                           _ai_cache_rows=ai_rows, claims=claims, signal_text=signal_text)
    result._input_digest = _digest_of(result)
    result.new_memories = [row for mid, row in after.items() if mid not in before]
    for mid, row in after.items():
        if mid in before and any(before[mid][f] != row[f] for f in TRACKED_FIELDS):
            result.changed_memories.append(MemoryChange(mid, row["entity_name"], row["attribute"], row["scope"],
                                                        row["value"], before[mid], row))
    return result


def is_stale(conn, result: PreviewResult) -> bool:
    return state_token(conn) != result.state_token


def commit(conn, result: PreviewResult) -> IngestReport:
    """Save the previewed input for real, with the normal ingest(). Refuses a stale preview, and a result
    changed after the preview; every check runs before anything is written (including the AI cache)."""
    if result._input_digest is None or _digest_of(result) != result._input_digest:
        raise ValueError("What was previewed (the text, source, trust, time received, extraction, claims or "
                         "AI reply) was changed after the preview. Preview again before saving.")
    if result.status != "ok":
        raise ValueError("This preview found nothing to save.")
    if is_stale(conn, result):
        raise StalePreview("Memory changed after this preview was made. Preview again before saving.")
    if result.claims is not None:         # structured claims: exactly the ones previewed, read by no extractor
        return ingest(conn, result.text, result.source_name, result.trust_level, observed_at=result.observed_at,
                      demo_claims=_structured(result.claims), claims_method="structured",
                      signal_text=result.signal_text)
    mode = result.mode
    if result.method == "rules":
        mode = "rules"                    # the preview fell back to (or used) rules: commit the same way
    elif result.method == "llm" and result._ai_cache_rows:
        with conn:                        # reuse the preview's AI reply; ingest() validates it again
            conn.executemany("INSERT OR IGNORE INTO llm_cache (key, response, created_at) VALUES (?, ?, ?)",
                             result._ai_cache_rows)
    return ingest(conn, result.text, result.source_name, result.trust_level,
                  observed_at=result.observed_at, mode=mode)
