"""'It changed': recording that a current memory's value has changed, and showing what that does to the
memories that depend on it (Stage 4D-3).

A change is an ordinary, explicit statement saved through the existing pipeline: a structured claim with the
memory's own entity, attribute and scope and the new value, from a named source. Its words are a sentence
MemoryMesh writes from what the person chose ("Server Orion's Python version (production) changed from 3.11
to 3.12 on 2026-03-01."), followed by the person's explanation; that is both the observation stored and the
text read for signals, so the change word and the date are really written in it. The decision engine must
answer REPLACE/supersede on exactly that memory; anything else (a refinement, a correction, a review, a
rejection, a new fact beside it) is refused and nothing is saved. The result is what any supersede records:
the old memory becomes historical (valid_to = the new value's start, superseded_at = the moment of the save),
the new one is current, with a decision row linking them and history rows on both. Nothing downstream is
rewritten: dependency_impact.trace() reads that history and flags the memories that rely on the old value.
No new decision type, status, table or column.

Two steps, no Streamlit here:
  prepare_it_changed(conn, ...)   reads only: checks the memory, the new value, the date, the source and the
                                  explanation, previews the save, and forecasts its impact (below). Refuses with
                                  ItChangedRefused unless the preview is exactly REPLACE/supersede on the memory.
  commit_it_changed(open_writer, prepared)
                                  open_writer() is the app's write helper (ui.state.write_connection for the
                                  store): the app write lock and a dedicated connection. Inside it, outside any
                                  transaction, every check runs again and the save and its forecast are made again
                                  at the time of the save; then BEGIN IMMEDIATE, every check again, the save (its
                                  blocks joined to the one transaction), the outcome is checked, and only then
                                  COMMIT; anything else is rolled back whole.

Forecast. The complete impact state (every flag: the memory, the change behind it, the path, the dependency
links, the environments and the reason) is read before the change, and again from a disposable in-memory copy
of the database on which the same save has been made (preview._disposable_copy; the live database is only
read). compare_states() sorts every flagged memory into one of five categories: new, another_reason,
reason_changed, cleared, unchanged. After the commit, the same comparison is made between the state read inside
the transaction before the save and a fresh trace after it, so the forecast and the actual result are compared
by the same rules (forecast_matched).

Sources (one rule, stricter than the other forms): there is no trust choice. A source is matched by name
regardless of case and spacing; an existing source keeps its stored trust and an unverified one is refused (if
several stored sources match and any is unverified, it is refused too). A new source is created as 'normal'
(db.get_or_create_source's own default), never 'verified': 'normal' means a named source, not an independently
verified one.

Time: always the moment of the save (db.now_iso()). The date the value changed is optional; when given it must
not be after today and must be after the current value's start when that start is exact (on or after it when
it is only an estimate). A date before an estimated start is refused: the sentence states the previous value,
and the engine then cannot verify which value held on that date (it would send it to review), so no date is
moved or invented. Without a date, the new value starts on the day it is saved, marked as an estimate.

Private names reused, each pinned by a contract test (tests/test_it_changed.py):
  revalidation._OneTransaction  each 'with conn:' block of ingest() becomes a SAVEPOINT inside the caller's one
                                transaction; commit(), rollback() and backup() are refused on it.
  preview._disposable_copy      an in-memory copy made with the SQLite backup API; the source is only read.
"""
import hashlib
import re
import sqlite3
import unicodedata
from dataclasses import dataclass, field
from datetime import date
from typing import Callable, Optional

from . import db, signals
from .dependency_impact import trace
from .memory import MAX_NOTE_CHARS
from .normalize import attribute_kind, attribute_label, is_dependency_attribute, is_more_specific, value_key
from .preview import PreviewResult, StalePreview, _disposable_copy, commit, is_stale, preview
from .revalidation import _OneTransaction

# Outcome statuses
CHANGED = "changed"
NOT_ELIGIBLE = "not_eligible"                 # unknown, not current, a link, an event or a multi-valued attribute
UNTRUSTED_SOURCE = "untrusted_source"         # no source, or an unverified one
INVALID_VALUE = "invalid_value"               # empty, too long, the same value, or a refinement
INVALID_DATE = "invalid_date"                 # not a date, in the future, or not after the current exact start
INVALID_EXPLANATION = "invalid_explanation"   # too short, too long, uncertain, a correction, or instructions
STALE = "stale"                               # memory changed after the check, or the prepared change was altered
UNEXPECTED_DECISION = "unexpected_decision"   # the engine would not supersede exactly this memory
FAILED = "failed"                             # the database failed: nothing was saved (rolled back)

EXPECTED_DECISION = ("REPLACE", "supersede")
NEW_SOURCE_TRUST = "normal"                   # the only level a new source gets here
TRUST_ORDER = ("unverified", "normal", "verified")
MIN_EXPLANATION_WORDS = 3
MAX_EXPLANATION_CHARS = 1000
MAX_VALUE_CHARS = 200
MAX_SOURCE_CHARS = 120

# Categories of compare_states(), in the order they are shown
NEW = "new"                                   # not flagged before, flagged after
ANOTHER_REASON = "another_reason"             # flagged before; every reason kept, at least one added
REASON_CHANGED = "reason_changed"             # flagged before and after; some reasons gone, some may be added
CLEARED = "cleared"                           # flagged before, not after
UNCHANGED = "unchanged"                       # the same reasons before and after
CATEGORIES = (NEW, ANOTHER_REASON, REASON_CHANGED, CLEARED, UNCHANGED)


class ItChangedRefused(Exception):
    """The change cannot be recorded. Nothing was written."""

    def __init__(self, status: str, message: str):
        super().__init__(message)
        self.status, self.message = status, message


def _refuse(status: str, message: str):
    raise ItChangedRefused(status, message)


# ---------------- the impact state and its comparison ----------------

@dataclass(frozen=True)
class Flag:
    """One reason a memory needs revalidation: one Impact of a trace, as plain comparable values."""
    memory_id: int
    entity: str
    attribute: str
    value: str
    scope: str                    # the flagged memory's environment
    change_memory_id: int         # the upstream memory that stopped being current
    change_new_memory_id: object  # the value that took over (None when it was ended)
    change_entity: str
    change_attribute: str
    change_scope: str             # the environment of the change
    change: str                   # superseded | refined | corrected | ended
    path: tuple                   # entity names, upstream first
    dependency_ids: tuple         # the dependency links followed
    reason: str                   # the full reason text (it includes the dates)

    @property
    def hops(self) -> int:
        return len(self.dependency_ids)

    def structure(self) -> tuple:
        """Everything but the reason text: what a flag is, without the dates written in its reason."""
        return (self.memory_id, self.entity, self.attribute, self.value, self.scope, self.change_memory_id,
                self.change_new_memory_id, self.change_entity, self.change_attribute, self.change_scope,
                self.change, self.path, self.dependency_ids)


def flag_state(result) -> tuple:
    """The complete impact state of a trace (or find_impacts report): every flag, sorted."""
    flags = {Flag(i.memory_id, i.entity, i.attribute, str(i.value), i.scope, i.change.memory_id,
                  i.change.new_memory_id, i.change.entity, i.change.attribute, i.change.scope, i.change.change,
                  tuple(i.path), tuple(i.dependency_ids), i.reason) for i in result.impacts}
    return tuple(sorted(flags, key=lambda f: (f.memory_id, f.change_memory_id, f.dependency_ids, f.reason)))


@dataclass(frozen=True)
class MemoryImpact:
    """What a change does to one flagged memory: its flags before and after, and the category."""
    memory_id: int
    entity: str
    attribute: str
    value: str
    scope: str
    category: str
    before: tuple                 # Flag
    after: tuple                  # Flag

    @property
    def added(self) -> tuple:
        return tuple(f for f in self.after if f not in self.before)

    @property
    def removed(self) -> tuple:
        return tuple(f for f in self.before if f not in self.after)

    @property
    def kept(self) -> tuple:
        return tuple(f for f in self.after if f in self.before)


def _category(before: tuple, after: tuple) -> str:
    if not before:
        return NEW
    if not after:
        return CLEARED
    if set(before) == set(after):
        return UNCHANGED
    return ANOTHER_REASON if set(before) <= set(after) else REASON_CHANGED


def compare_states(before: tuple, after: tuple) -> tuple:
    """One MemoryImpact per memory flagged before or after, by category (CATEGORIES order), then memory id.
    Flags are compared whole: the memory, the change, the path, the links, both environments and the reason."""
    ids = sorted({f.memory_id for f in before} | {f.memory_id for f in after})
    found = []
    for memory_id in ids:
        b = tuple(f for f in before if f.memory_id == memory_id)
        a = tuple(f for f in after if f.memory_id == memory_id)
        first = (a or b)[0]
        found.append(MemoryImpact(memory_id, first.entity, first.attribute, first.value, first.scope,
                                  _category(b, a), b, a))
    return tuple(sorted(found, key=lambda m: (CATEGORIES.index(m.category), m.memory_id)))


@dataclass(frozen=True)
class Forecast:
    """The impact state before a change and after it (made on a disposable copy), and their comparison."""
    before: tuple
    after: tuple
    impacts: tuple                # MemoryImpact
    new_memory_id: int            # the id the new value gets (the copy keeps SQLite's id counter)

    def of(self, category: str) -> tuple:
        return tuple(m for m in self.impacts if m.category == category)

    def structure(self) -> tuple:
        """The forecast without the reason texts (their dates move with the time of the save)."""
        return (tuple(f.structure() for f in self.before), tuple(f.structure() for f in self.after),
                tuple((m.memory_id, m.category) for m in self.impacts), self.new_memory_id)


# ---------------- prepared change and outcome ----------------

@dataclass(frozen=True)
class ChangePreview:
    """A checked, previewed change, ready for commit_it_changed(). Frozen; also fingerprinted."""
    memory_id: int
    entity: str
    attribute: str
    scope: str
    old_value: str
    old_valid_from: Optional[str]
    old_valid_from_approx: bool
    new_value: str
    changed_on: Optional[str]       # the date the value changed, as given ('YYYY-MM-DD'), or None
    source: str                     # the stored name of an existing source, or the new source's name
    trust: str                      # the stored trust of an existing source, or 'normal' for a new one
    new_source: bool
    explanation: str
    previewed_at: str               # when the check was made; the save uses the time of the save
    decision: str                   # 'REPLACE/supersede'
    decision_explanation: str
    forecast: Forecast = field(repr=False)
    result: PreviewResult = field(repr=False, compare=False)
    digest: str = field(default="", repr=False, compare=False)

    @property
    def new_memory_id(self) -> int:
        return self.forecast.new_memory_id


@dataclass
class ItChangedOutcome:
    status: str
    message: str
    memory_id: Optional[int] = None
    saved: bool = False                   # True only after the transaction committed
    new_memory_id: Optional[int] = None
    changed_at: Optional[str] = None      # the moment of the save
    valid_from: Optional[str] = None      # the new value's start as stored
    valid_from_approx: Optional[bool] = None
    old_valid_from: Optional[str] = None  # the old value's start as stored after the save (None = unknown)
    old_valid_to: Optional[str] = None
    entity: Optional[str] = None
    attribute: Optional[str] = None
    scope: Optional[str] = None
    old_value: Optional[str] = None
    new_value: Optional[str] = None
    source: Optional[str] = None
    trust: Optional[str] = None
    new_source: Optional[bool] = None
    decision: Optional[str] = None        # the decision actually recorded
    decision_id: Optional[int] = None
    observation_id: Optional[int] = None
    before: Optional[tuple] = None        # the impact state read inside the transaction, before the save
    after: Optional[tuple] = None         # a fresh trace after the commit (None if it could not be read)
    impacts: Optional[tuple] = None       # compare_states(before, after)
    forecast_matched: Optional[bool] = None

    @property
    def ok(self) -> bool:
        return self.status == CHANGED

    def of(self, category: str) -> tuple:
        return tuple(m for m in (self.impacts or ()) if m.category == category)


# ---------------- checks (read only) ----------------

def _clean(text) -> str:
    return re.sub(r"\s+", " ", text if isinstance(text, str) else "").strip()


def _has_control(text: str) -> bool:
    return any(unicodedata.category(ch).startswith("C") for ch in text)


def _eligible(row) -> str:
    """'' if the memory can be reported as changed, else why not."""
    if row["status"] != "active":
        return "not current"
    if is_dependency_attribute(row["attribute"]):
        return "a dependency link"
    kind = attribute_kind(row["attribute"])
    if kind == "event":
        return "a one-off event"
    if kind == "multi":
        return "a value of an attribute that can hold several values at once"
    return ""


def _successor(conn, memory_id: int) -> str:
    """' (to 3.12, M8, recorded 2026-03-02)' when a decision replaced the memory, else ''."""
    r = conn.execute("SELECT d.memory_id, d.created_at, m.value FROM decisions d JOIN memories m ON m.id = d.memory_id "
                     "WHERE d.related_memory_id = ? AND d.decision IN ('REPLACE', 'MODIFY') AND d.memory_id != ? "
                     "ORDER BY d.id DESC LIMIT 1", (memory_id, memory_id)).fetchone()
    return f" (to {r['value']}, M{r['memory_id']}, recorded {str(r['created_at'])[:10]})" if r else ""


def _memory(conn, memory_id):
    if not isinstance(memory_id, int) or isinstance(memory_id, bool):
        _refuse(NOT_ELIGIBLE, f"{memory_id!r} is not a memory id.")
    row = db.get_memory(conn, memory_id)
    if row is None:
        _refuse(NOT_ELIGIBLE, f"There is no memory M{memory_id}.")
    problem = _eligible(row)
    if problem == "not current":
        _refuse(NOT_ELIGIBLE, f"M{memory_id} is no longer current (it is {row['status'].replace('_', ' ')})"
                              f"{_successor(conn, memory_id)}. Only a current value can be reported as changed; "
                              "nothing was saved.")
    if problem:
        _refuse(NOT_ELIGIBLE, f"M{memory_id} is {problem}, so it cannot be reported as changed here.")
    return row


def changeable(conn) -> list:
    """The memories that can be reported as changed: current, not links, events or multi-valued attributes.
    Sorted by subject, attribute, environment."""
    rows = conn.execute(db.MEMORY_SELECT + " WHERE m.status = 'active'").fetchall()
    return sorted((r for r in rows if not _eligible(r)),
                  key=lambda r: (r["entity_name"].lower(), r["attribute"], r["scope"], r["id"]))


def check_new_value(row, new_value) -> str:
    value = _clean(new_value)
    label = attribute_label(row["attribute"])
    if not value:
        _refuse(INVALID_VALUE, f"Write the new {label.lower()}.")
    if len(value) > MAX_VALUE_CHARS:
        _refuse(INVALID_VALUE, f"The new value is {len(value):,} characters long; the limit is {MAX_VALUE_CHARS}.")
    if _has_control(value):
        _refuse(INVALID_VALUE, "The new value contains a control character. Write it on one line, as plain text.")
    old = str(row["value"])
    if value_key(row["attribute"], value) == value_key(row["attribute"], old):
        _refuse(INVALID_VALUE, f"{value} is the value MemoryMesh already has. If it is still correct, use "
                               "'Still true' instead.")
    if is_more_specific(value_key(row["attribute"], value), value_key(row["attribute"], old)):
        _refuse(INVALID_VALUE, f"{value} is a more specific form of {old} (a refinement), not a change of value. "
                               "Refinements are not recorded here; add the detail on the Add page.")
    return value


def check_date(row, changed_on, now: str) -> Optional[str]:
    """The change date as 'YYYY-MM-DD', or None when not given. Refuses a date that is not a date, is after
    today, or is not after the current value's exact start."""
    if changed_on in (None, ""):
        return None
    if isinstance(changed_on, date):
        changed_on = changed_on.isoformat()
    if not isinstance(changed_on, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", changed_on.strip()):
        _refuse(INVALID_DATE, f"{changed_on!r} is not a date (YYYY-MM-DD).")
    changed_on = changed_on.strip()
    try:
        date.fromisoformat(changed_on)
    except ValueError:
        _refuse(INVALID_DATE, f"{changed_on} is not a real date.")
    if changed_on > now[:10]:
        _refuse(INVALID_DATE, f"{changed_on} is in the future. Record a change once it has happened.")
    start = row["valid_from"]
    if start and not row["valid_from_approx"] and changed_on <= start[:10]:
        _refuse(INVALID_DATE, f"{changed_on} is not after {start[:10]}, when the current value {row['value']} "
                              "started (an exact date). A change must come after it; an earlier date would be a "
                              "correction of history, which is not recorded here.")
    if start and row["valid_from_approx"] and changed_on < start[:10]:
        _refuse(INVALID_DATE, f"{changed_on} is before {start[:10]}, the estimated start of the current value "
                              f"{row['value']} (the day it was recorded). MemoryMesh cannot tell what the value was "
                              "on that date, so it will not move or invent dates: leave the date empty, or record "
                              "it as a note on the Add page, where a conflict goes to review.")
    return changed_on


def check_explanation(explanation: str) -> str:
    """The explanation, trimmed, if it says plainly how the person knows. Refuses empty or very short text and
    wording that is uncertain, describes a correction, or contains instructions (the existing signal patterns)."""
    text = _clean(explanation)
    if not text:
        _refuse(INVALID_EXPLANATION, "Explain how you know it changed (what you checked).")
    if len(re.findall(r"[A-Za-z0-9]+", text)) < MIN_EXPLANATION_WORDS:
        _refuse(INVALID_EXPLANATION, f"The explanation is too short: say what you checked (at least "
                                     f"{MIN_EXPLANATION_WORDS} words).")
    if len(text) > MAX_EXPLANATION_CHARS:
        _refuse(INVALID_EXPLANATION, f"The explanation is {len(text):,} characters; the limit is "
                                     f"{MAX_EXPLANATION_CHARS:,}.")
    found = [(signals.find_uncertainty(text), "sounds uncertain", "If you are not sure, do not record it."),
             (signals.find_correction(text), "describes a correction",
              "A correction (the old value was never right) is not a change and is not recorded here."),
             (signals.find_injection(text), "contains instruction-like text", "")]
    for match, problem, advice in found:
        if match:
            word = match.group(0) if hasattr(match, "group") else match
            _refuse(INVALID_EXPLANATION, f"The explanation {problem} ('{word}'). {advice}".strip())
    return text


def _source_key(name: str) -> str:
    return _clean(name).casefold()


def resolve_source(conn, source_name) -> tuple:
    """(name, trust, new). A stored source matching the name regardless of case and spacing keeps its stored
    name and trust; an unverified one is refused. A new source is 'normal'. There is no way to pass a trust."""
    name = _clean(source_name)
    if not name:
        _refuse(UNTRUSTED_SOURCE, "Say who reports the change: a source name is required.")
    if len(name) > MAX_SOURCE_CHARS:
        _refuse(UNTRUSTED_SOURCE, f"The source name is {len(name):,} characters long; the limit is "
                                  f"{MAX_SOURCE_CHARS}.")
    if _has_control(name):
        _refuse(UNTRUSTED_SOURCE, "The source name contains a control character. Write it on one line.")
    key = _source_key(name)
    matches = [r for r in conn.execute("SELECT name, trust_level FROM sources ORDER BY id")
               if _source_key(r["name"]) == key]
    if not matches:
        return name, NEW_SOURCE_TRUST, True
    if any(r["trust_level"] not in ("verified", "normal") for r in matches):
        shown = ", ".join(f"'{r['name']}' ({r['trust_level']})" for r in matches)
        _refuse(UNTRUSTED_SOURCE, f"'{name}' matches a stored source that is not trusted: {shown}. A change from it "
                                  "would not be accepted, and its trust level is never changed here. Name a source "
                                  "that is verified or normal.")
    exact = [r for r in matches if r["name"] == name]
    chosen = exact[0] if exact else min(matches, key=lambda r: TRUST_ORDER.index(r["trust_level"]))
    return chosen["name"], chosen["trust_level"], False


# ---------------- the claim, the sentence and the expected outcome ----------------

def sentence(row, new_value: str, changed_on: Optional[str]) -> str:
    where = "" if row["scope"] == "general" else f" ({row['scope']})"
    when = f" on {changed_on}" if changed_on else ""
    return (f"{row['entity_name']}'s {attribute_label(row['attribute'])}{where} changed from {row['value']} "
            f"to {new_value}{when}.")


def _text(row, new_value: str, changed_on: Optional[str], explanation: str) -> str:
    return f"{sentence(row, new_value, changed_on)} {explanation}"


def _claim(row, new_value: str, changed_on: Optional[str]) -> list:
    return [{"entity": row["entity_name"], "attribute": row["attribute"], "value": new_value,
             "scope": row["scope"], "valid_from": changed_on, "claim_type": "update"}]


def _expected(result: PreviewResult, memory_id: int) -> str:
    """'' if the preview is exactly one REPLACE/supersede of memory_id, else what is wrong."""
    if result.status != "ok" or result.error:
        return f"the change could not be previewed ({result.error or 'nothing found'})"
    got = [(d.decision, d.sub_type, d.related_memory_id) for d in result.decisions]
    if got != [(*EXPECTED_DECISION, memory_id)] or result.decisions[0].memory_id == memory_id:
        shown = ", ".join(f"{d}/{s}" + (f" of M{m}" if m else "") for d, s, m in got) or "no decision"
        return f"MemoryMesh would record {shown}, not a change of M{memory_id}"
    return ""


def _outcome_problem(report, memory_id: int) -> str:
    """'' if the save recorded exactly one REPLACE/supersede of memory_id (a new memory), else what it did."""
    got = [(o.decision.decision, o.decision.sub_type, o.decision.target_id, o.memory_id) for o in report.outcomes]
    if report.error or len(got) != 1 or got[0][:3] != (*EXPECTED_DECISION, memory_id) or got[0][3] in (None,
                                                                                                      memory_id):
        shown = ", ".join(f"{d}/{s}" + (f" of M{t}" if t else "") for d, s, t, _ in got) or "no decision"
        return f"MemoryMesh decided {shown}{' (' + report.error + ')' if report.error else ''}"
    return ""


def _forecast(conn, result: PreviewResult, memory_id: int) -> Forecast:
    """The complete impact state now, and after the same save made on a disposable copy. Reads `conn` only."""
    before = flag_state(trace(conn))
    with _disposable_copy(conn) as copy:
        report = commit(copy, result)
        problem = _outcome_problem(report, memory_id)
        if problem:
            _refuse(UNEXPECTED_DECISION, f"Not recorded: {problem}, not a change of M{memory_id}. Nothing was saved.")
        after = flag_state(trace(copy))
        new_id = report.outcomes[0].memory_id
    return Forecast(before, after, compare_states(before, after), new_id)


def _digest(p: ChangePreview) -> str:
    fields = (p.memory_id, p.entity, p.attribute, p.scope, p.old_value, p.old_valid_from, p.old_valid_from_approx,
              p.new_value, p.changed_on, p.source, p.trust, p.new_source, p.explanation, p.previewed_at, p.decision,
              p.forecast, p.result.state_token, p.result.text, p.result.source_name, p.result.trust_level,
              p.result.signal_text, repr(p.result.claims))
    return hashlib.sha256(repr(fields).encode("utf-8")).hexdigest()


# ---------------- step 1: prepare (reads only) ----------------

def prepare_it_changed(conn, memory_id: int, new_value: str, source_name: str, explanation: str,
                       changed_on=None) -> ChangePreview:
    """Check, preview and forecast a change of a current memory's value. Writes nothing. Raises
    ItChangedRefused. changed_on: the date the value changed ('YYYY-MM-DD' or a date), or None."""
    row = _memory(conn, memory_id)
    value = check_new_value(row, new_value)
    now = db.now_iso()
    when = check_date(row, changed_on, now)
    text = check_explanation(explanation)
    name, trust, new = resolve_source(conn, source_name)
    note = _text(row, value, when, text)
    if len(note) > MAX_NOTE_CHARS:
        _refuse(INVALID_EXPLANATION, "The explanation is too long to be saved with this change's description.")
    result = preview(conn, note, name, trust, observed_at=now, claims=_claim(row, value, when), signal_text=note)
    problem = _expected(result, memory_id)
    if problem:
        _refuse(UNEXPECTED_DECISION, f"Not recorded: {problem}. Nothing was saved.")
    forecast = _forecast(conn, result, memory_id)
    decision = result.decisions[0]
    prepared = ChangePreview(memory_id, row["entity_name"], row["attribute"], row["scope"], str(row["value"]),
                             row["valid_from"], bool(row["valid_from_approx"]), value, when, name, trust, new, text,
                             now, f"{decision.decision}/{decision.sub_type}", decision.explanation, forecast, result)
    object.__setattr__(prepared, "digest", _digest(prepared))
    return prepared


# ---------------- step 2: commit (one locked operation, one SQLite transaction) ----------------

def _current(conn, prepared: ChangePreview, now: str):
    """The memory's row if it can still be changed exactly as prepared; else ItChangedRefused. Any save since the
    check (this change saved once already, another change, a review, any other note) makes it stale."""
    if is_stale(conn, prepared.result):
        row = db.get_memory(conn, prepared.memory_id)
        if row is not None and row["status"] != "active":
            _memory(conn, prepared.memory_id)           # says it is no longer current, and what replaced it
        _refuse(STALE, "Memory changed after this change was checked (another save, review or change). Nothing was "
                       "saved; check it again.")
    row = _memory(conn, prepared.memory_id)
    if (row["entity_name"], row["attribute"], row["scope"], str(row["value"]), row["valid_from"],
            bool(row["valid_from_approx"])) != (prepared.entity, prepared.attribute, prepared.scope,
                                                prepared.old_value, prepared.old_valid_from,
                                                prepared.old_valid_from_approx):
        _refuse(STALE, f"M{prepared.memory_id} no longer says what was checked. Nothing was saved; check it again.")
    check_new_value(row, prepared.new_value)
    check_date(row, prepared.changed_on, now)
    if resolve_source(conn, prepared.source) != (prepared.source, prepared.trust, prepared.new_source):
        _refuse(STALE, "The source changed after this change was checked. Nothing was saved; check it again.")
    return row


def _actual_after(writer) -> tuple:
    """The complete impact state after the commit (a fresh trace). Separate so a failure here is never
    mistaken for a failed save."""
    return flag_state(trace(writer))


def _summary(o: ItChangedOutcome) -> str:
    where = "" if o.scope == "general" else f" ({o.scope})"
    head = (f"Saved: {o.entity}'s {attribute_label(o.attribute)}{where} changed from {o.old_value} [M{o.memory_id}] "
            f"to {o.new_value} [M{o.new_memory_id}], according to {o.source} ({o.trust}).")
    if o.impacts is None:
        return head + (" What it flags could not be worked out after the save (the change itself is saved); "
                       "reload the page to see it.")
    counts = [(len(o.of(NEW)), "now needs revalidation", "now need revalidation"),
              (len(o.of(ANOTHER_REASON)), "has another reason", "have another reason"),
              (len(o.of(REASON_CHANGED)), "has changed reasons", "have changed reasons"),
              (len(o.of(CLEARED)), "no longer needs it", "no longer need it")]
    parts = [f"{n} {'memory' if n == 1 else 'memories'} {one if n == 1 else many}" for n, one, many in counts if n]
    return head + (" " + "; ".join(parts) + "." if parts else " No dependent memory needs revalidation because of it.")


def commit_it_changed(open_writer: Callable, prepared: ChangePreview) -> ItChangedOutcome:
    """Save a prepared change. Either exactly one REPLACE/supersede of the memory is committed, or nothing at all
    (no observation, source, entity, memory, decision, history or evidence). Never reports success before the
    commit.

    Inside open_writer() (the app's write lock and a dedicated connection):
      1. outside any transaction: every check again, then a fresh preview and forecast at the time of the save
         (a copy cannot be made inside a write transaction); the forecast must still have the structure that was
         shown when the change was checked;
      2. BEGIN IMMEDIATE: SQLite's write reservation; no other connection or process can write until it ends;
      3. every check again; the data must be exactly what the fresh preview read (the state token), and the
         impact state must be the forecast's 'before';
      4. the save (preview.commit -> memory.ingest, each of its blocks a savepoint of this one transaction);
      5. the outcome must be exactly one REPLACE/supersede of the memory: COMMIT; anything else, or any error:
         ROLLBACK;
      6. after the commit: a fresh trace, compared with the state from step 3 by compare_states(), and with the
         forecast's 'after' (forecast_matched). A failure here is reported as saved, with the impact unknown."""
    memory_id = getattr(prepared, "memory_id", None)

    def refused(status, message):
        return ItChangedOutcome(status, message, memory_id=memory_id)

    if not isinstance(prepared, ChangePreview) or prepared.digest != _digest(prepared):
        return refused(STALE, "This change was altered after it was checked. Nothing was saved; check it again.")
    text = _text({"entity_name": prepared.entity, "attribute": prepared.attribute, "scope": prepared.scope,
                  "value": prepared.old_value}, prepared.new_value, prepared.changed_on, prepared.explanation)
    if text != prepared.result.text:
        return refused(STALE, "This change was altered after it was checked. Nothing was saved; check it again.")
    try:
        with open_writer() as writer:
            if writer.in_transaction:          # never fold someone else's unfinished transaction into this one
                return refused(FAILED, "The write connection already has an unfinished transaction. Nothing was "
                                       "saved.")
            now = db.now_iso()
            row = _current(writer, prepared, now)                                          # 1
            claims = _claim(row, prepared.new_value, prepared.changed_on)
            fresh = preview(writer, text, prepared.source, prepared.trust, observed_at=now, claims=claims,
                            signal_text=text)
            problem = _expected(fresh, memory_id)
            if problem:
                return refused(UNEXPECTED_DECISION, f"Not recorded: {problem}. Nothing was saved.")
            forecast = _forecast(writer, fresh, memory_id)
            if forecast.structure() != prepared.forecast.structure():
                return refused(STALE, "What this change would flag is no longer what was shown when it was checked. "
                                      "Nothing was saved; check it again.")
            writer.execute("BEGIN IMMEDIATE")                                              # 2
            try:
                conn = _OneTransaction(writer)
                _current(conn, prepared, now)                                              # 3
                if is_stale(conn, fresh):
                    _refuse(STALE, "Memory changed while this change was being saved. Nothing was saved; check it "
                                   "again.")
                before = flag_state(trace(conn))
                if before != forecast.before:
                    _refuse(STALE, "The revalidation state changed while this change was being saved. Nothing was "
                                   "saved; check it again.")
                report = commit(conn, fresh)                                               # 4
                problem = _outcome_problem(report, memory_id)
                if problem:                                                                # 5
                    writer.rollback()
                    return refused(UNEXPECTED_DECISION, f"Not recorded: {problem}, not a change of M{memory_id}. "
                                                        "It was rolled back: nothing was saved.")
                writer.commit()
            finally:
                if writer.in_transaction:
                    writer.rollback()
            # Committed. From here nothing may report the save as failed.
            saved = report.outcomes[0]
            outcome = ItChangedOutcome(
                CHANGED, "", memory_id, True, saved.memory_id, now, entity=prepared.entity,
                attribute=prepared.attribute, scope=prepared.scope, old_value=prepared.old_value,
                new_value=prepared.new_value, source=prepared.source, trust=prepared.trust,
                new_source=prepared.new_source, decision="/".join(EXPECTED_DECISION), decision_id=saved.decision_id,
                observation_id=report.observation_id, before=before)
            try:                                                                           # 6
                new_row, old_row = db.get_memory(writer, saved.memory_id), db.get_memory(writer, memory_id)
                outcome.valid_from, outcome.valid_from_approx = new_row["valid_from"], bool(new_row["valid_from_approx"])
                outcome.old_valid_from, outcome.old_valid_to = old_row["valid_from"], old_row["valid_to"]
                after = _actual_after(writer)
                outcome.after, outcome.impacts = after, compare_states(before, after)
                outcome.forecast_matched = after == forecast.after
            except Exception:                  # the change is committed; only its impact could not be read
                outcome.after = outcome.impacts = outcome.forecast_matched = None
            outcome.message = _summary(outcome)
    except ItChangedRefused as exc:
        return refused(exc.status, exc.message)
    except StalePreview as exc:
        return refused(STALE, f"Nothing was saved. {exc}")
    except sqlite3.Error as exc:
        # Raised before the commit (the post-commit trace has its own handler): rolled back whole
        return refused(FAILED, f"Nothing was saved: the database failed ({exc}). The change was rolled back "
                               "completely; the memory was not changed.")
    return outcome
