"""Managing dependency links (Stage 4E): inspecting every link, editing one, removing one. No Streamlit here.

A dependency link is an ordinary memory (normalize.DEPENDENCY_ATTRIBUTES): entity = the dependent subject,
attribute = depends_on_<watched attribute>, value = the upstream subject, scope = the environment. So:

  * Nothing is ever deleted. Removing a link ENDS it, the way a reviewer ends a value (memory.resolve_review):
    status active -> historical, valid_to = the day, superseded_at = the moment, with a human decision
    (MODIFY / dependency_removed) and two memory_history rows ('ended', on status and valid_to). The person's
    statement is stored as an observation from a named source, so who removed it and why stays on record. The
    link's own memory, evidence and history are kept; no other memory is touched.
  * Editing a link (another upstream subject, another dependency type, another environment) records the new link
    through the existing pipeline (dependency_form.check, a structured claim, memory.ingest, engine.decide: the
    engine must answer COEXIST on a new memory) and, in the same transaction, ends the old link with a human
    decision (MODIFY / dependency_edited, memory_id = the new link, related_memory_id = the old one) and
    'superseded' history rows. dependency_impact.upstream_changes() then reads it as "changed from <old
    upstream> to <new upstream>", the graph draws new -> old ('replaced') and the timeline explains it. The
    dependent subject cannot be changed: that would be another link (remove this one, then add the other).
  * A link's own change flags nothing (no link watches a depends_on_* attribute). What changes is which memories
    the remaining links reach: a removed link stops carrying upstream changes, so memories flagged only through it
    are no longer flagged; an edited link carries the changes of its new upstream. Dependent memories themselves
    are never rewritten, and no flag is stored: a fresh trace decides.

Two steps, as for Still True and It changed:
  prepare_edit(conn, ...) / prepare_removal(conn, ...)   read only: validate, then make the same operation on a
      disposable in-memory copy (preview._disposable_copy) to get the engine's decision and the complete impact
      state after it (it_changed.flag_state / compare_states). Raise DependencyChangeRefused.
  commit_change(open_writer, plan)   open_writer() is ui.state.write_connection for the store (the app write lock
      and a dedicated connection). Outside any transaction: every check again and a fresh forecast at the time of
      the save; it must match the plan. Then BEGIN IMMEDIATE, the memory state must still be the one the plan was
      made on (preview.state_token), the operation (ingest's blocks become savepoints: revalidation._OneTransaction),
      then the exact rows written are verified (counts, statuses, values, the decision) and the impact state after
      it must be the forecast; only then COMMIT. Anything else rolls the whole operation back.

Inspection: inventory(conn) lists every current link with what it is (dependent, type, upstream, environment), how
it is followed (or why it cannot be), its upstream values and the dependent's facts it watches over, what it flags
now, and its problems (self-reference, unknown upstream, duplicate, overlap across environments, loop, no upstream
value to watch, nothing to flag, a claim about it waiting for review); plus every past link and how it ended.

No new table, column, status or decision type: two new sub_types of the existing human MODIFY decision
(dependency_edited, dependency_removed), neither of which is a confirmation (confidence.CONFIRMING_HUMAN_DECISIONS).

Private names reused, each pinned by a contract test (tests/test_dependency_manage.py):
  dependency_impact._compatible  the environment rule of impact detection (equal, or either is 'general')
  dependency_impact._flaggable   the dependent's memories a change can mark
  preview._disposable_copy       an in-memory copy made with the SQLite backup API; the source is only read
  revalidation._OneTransaction   each 'with conn:' block of ingest() becomes a SAVEPOINT inside the one transaction
"""
import hashlib
import json
import re
import sqlite3
import unicodedata
from collections import defaultdict, deque
from dataclasses import dataclass, field
from typing import Callable, Optional

from . import db, dependency_form, signals
from .dependency_impact import _compatible, _flaggable, find_impacts, trace
from .it_changed import CATEGORIES, ItChangedRefused, compare_states, flag_state, resolve_source
from .memory import ingest
from .normalize import attribute_label, entity_key, is_dependency_attribute, upstream_attribute, value_key
from .preview import _disposable_copy, state_token
from .revalidation import _OneTransaction

# Outcome statuses
EDITED = "edited"
REMOVED = "removed"
NOT_ELIGIBLE = "not_eligible"                 # no such link, not a link, not current, or starting after today
INVALID = "invalid"                           # the edited link is not valid (dependency_form's own checks)
NO_CHANGE = "no_change"                       # the edit names exactly the link as it is
DUPLICATE = "duplicate"                       # the edited link is already recorded as another current link
UNTRUSTED_SOURCE = "untrusted_source"         # no source, or an unverified one (it_changed.resolve_source)
INVALID_EXPLANATION = "invalid_explanation"   # missing, too short or long, uncertain, or instruction-like
STALE = "stale"                               # memory changed after the check, or the plan was altered
UNEXPECTED_DECISION = "unexpected_decision"   # the engine would not record the new link as a new current link
FAILED = "failed"                             # the database failed or the rows were not as expected: rolled back

EDIT, REMOVE = "edit", "remove"
EDIT_DECISION = ("MODIFY", "dependency_edited")
REMOVE_DECISION = ("MODIFY", "dependency_removed")
EXPECTED_NEW_LINK = "COEXIST"                 # the engine's answer for a new value of a multi-valued attribute
MIN_EXPLANATION_WORDS = 3
MAX_EXPLANATION_CHARS = 1000

# Issues found by inspection
SELF_REFERENCE = "self_reference"
UNKNOWN_UPSTREAM = "unknown_upstream"
DUPLICATE_LINK = "duplicate"
OVERLAP = "overlap"
LOOP = "loop"
NO_UPSTREAM_VALUE = "no_upstream_value"
NOTHING_TO_FLAG = "nothing_to_flag"
PENDING_REVIEW = "pending_review"
CARRIES_CHANGE = "carries_change"
BROKEN, WARNING, INFO = "broken", "warning", "info"
ISSUE_TITLES = {
    SELF_REFERENCE: "Depends on itself",
    UNKNOWN_UPSTREAM: "Unknown upstream",
    DUPLICATE_LINK: "Recorded twice",
    OVERLAP: "Also recorded for another environment",
    LOOP: "Part of a loop",
    NO_UPSTREAM_VALUE: "Nothing to watch yet",
    NOTHING_TO_FLAG: "Nothing to mark",
    PENDING_REVIEW: "A claim about it is waiting for review",
    CARRIES_CHANGE: "Carries an upstream change",
}


class DependencyChangeRefused(Exception):
    """The edit or removal cannot be made. Nothing was written."""

    def __init__(self, status: str, message: str):
        super().__init__(message)
        self.status, self.message = status, message


def _refuse(status: str, message: str):
    raise DependencyChangeRefused(status, message)


def _clean(text) -> str:
    return re.sub(r"\s+", " ", text if isinstance(text, str) else "").strip()


def type_label(attribute: str) -> str:
    """'depends_on_python_version' -> 'Python version'."""
    return attribute_label(upstream_attribute(attribute)) if is_dependency_attribute(attribute) else attribute


def where(scope: str) -> str:
    return "every environment" if scope == "general" else scope


# ---------------- inspection (reads only) ----------------

@dataclass(frozen=True)
class Issue:
    kind: str
    severity: str                 # broken (cannot be followed) | warning | info
    message: str

    @property
    def title(self) -> str:
        return ISSUE_TITLES[self.kind]


@dataclass
class Fact:
    """A memory shown beside a link: an upstream value it watches, or a fact of the dependent it covers."""
    memory_id: int
    attribute: str
    value: str
    scope: str
    flagged: bool = False


@dataclass
class LinkView:
    memory_id: int
    dependent_id: int
    dependent: str
    attribute: str                # depends_on_*
    watched: str                  # the upstream attribute, e.g. python_version
    upstream_value: str           # as stored (the upstream subject's name)
    upstream_id: Optional[int]    # None when no subject has that name
    upstream: Optional[str]       # the stored subject name, when known
    scope: str
    recorded_at: str
    source: str
    followed: bool                # True when dependency_impact follows it (an edge)
    issues: list = field(default_factory=list)
    flags: list = field(default_factory=list)            # memory ids flagged now through this link
    upstream_values: list = field(default_factory=list)  # Fact: current watched values it relies on
    covers: list = field(default_factory=list)           # Fact: the dependent's facts it can mark
    relied_on_by: list = field(default_factory=list)     # (link id, subject) links that continue the chain

    @property
    def type(self) -> str:
        return type_label(self.attribute)

    @property
    def title(self) -> str:
        return f"{self.dependent} depends on {self.upstream or self.upstream_value}"

    def sentence(self) -> str:
        return dependency_form.sentence(self.dependent, self.upstream or self.upstream_value, self.attribute,
                                        self.scope)

    @property
    def broken(self) -> bool:
        return any(i.severity == BROKEN for i in self.issues)

    @property
    def warnings(self) -> list:
        return [i for i in self.issues if i.severity == WARNING]


@dataclass
class PastLink:
    memory_id: int
    dependent: str
    attribute: str
    upstream_value: str
    scope: str
    status: str
    ended_at: Optional[str]
    how: str                      # removed | edited | ended | corrected | replaced
    replaced_by: Optional[int]
    explanation: str

    @property
    def type(self) -> str:
        return type_label(self.attribute)


@dataclass
class Inventory:
    links: list                   # LinkView, current links
    past: list                    # PastLink, newest first
    pending: int                  # dependency claims waiting for review
    report: object = field(default=None, repr=False)

    @property
    def is_empty(self) -> bool:
        return not self.links and not self.past and not self.pending

    def counts(self) -> dict:
        return {"links": len(self.links), "followed": sum(1 for l in self.links if l.followed),
                "broken": sum(1 for l in self.links if l.broken),
                "warnings": sum(1 for l in self.links if l.warnings),
                "carrying": sum(1 for l in self.links if l.flags)}

    def get(self, memory_id: int) -> Optional[LinkView]:
        return next((l for l in self.links if l.memory_id == memory_id), None)


def _reaches(edges_by_downstream: dict, start: int, goal: int, watched: str) -> bool:
    """True if `start` depends, directly or through other links watching `watched`, on `goal`."""
    seen, queue = {start}, deque([start])
    while queue:
        current = queue.popleft()
        for upstream_id in edges_by_downstream.get((current, watched), ()):
            if upstream_id == goal:
                return True
            if upstream_id not in seen:
                seen.add(upstream_id)
                queue.append(upstream_id)
    return False


def inventory(conn, report=None) -> Inventory:
    """Every current dependency link with its state, and every past link. Reads only. Pass a find_impacts()
    report already made for this render to avoid running detection twice."""
    report = find_impacts(conn) if report is None else report
    entities = {r["key"]: r for r in conn.execute("SELECT id, key, name FROM entities")}
    rows = conn.execute(db.MEMORY_SELECT + " WHERE m.status = 'active' ORDER BY m.id").fetchall()
    link_rows = [r for r in rows if is_dependency_attribute(r["attribute"])]
    followed = {edge.memory_id for edge in report.edges}
    ignored = {item.memory_id: item for item in report.ignored}
    flags = defaultdict(set)
    for impact in report.impacts:
        for link_id in impact.dependency_ids:
            flags[link_id].add(impact.memory_id)
    flagged = {impact.memory_id for impact in report.impacts}
    by_downstream = defaultdict(set)
    for edge in report.edges:
        by_downstream[(edge.downstream_id, edge.watched)].add(edge.upstream_id)
    pending = conn.execute("SELECT entity_id, attribute, COUNT(*) AS n FROM memories WHERE status = 'pending_review' "
                           "GROUP BY entity_id, attribute").fetchall()
    pending_by = {(r["entity_id"], r["attribute"]): r["n"] for r in pending}

    links = []
    for r in link_rows:
        watched = upstream_attribute(r["attribute"])
        target = entities.get(entity_key(str(r["value"]).strip(" .")))
        view = LinkView(r["id"], r["entity_id"], r["entity_name"], r["attribute"], watched, r["value"],
                        target["id"] if target else None, target["name"] if target else None, r["scope"],
                        r["recorded_at"], r["source_name"], r["id"] in followed)
        view.flags = sorted(flags.get(r["id"], ()))
        if r["id"] in ignored:
            kind = SELF_REFERENCE if target is not None and target["id"] == r["entity_id"] else UNKNOWN_UPSTREAM
            view.issues.append(Issue(kind, BROKEN, ignored[r["id"]].reason + " Edit it to name the right "
                                                                             "subject, or remove it."))
        if target is not None and target["id"] != r["entity_id"]:
            view.upstream_values = [Fact(u["id"], u["attribute"], u["value"], u["scope"], u["id"] in flagged)
                                    for u in rows if u["entity_id"] == target["id"] and u["attribute"] == watched
                                    and _compatible(u["scope"], r["scope"])]
        view.covers = [Fact(f["id"], f["attribute"], f["value"], f["scope"], f["id"] in flagged)
                       for f in _flaggable(conn, r["entity_id"]) if _compatible(f["scope"], r["scope"])]
        view.relied_on_by = [(edge.memory_id, edge.downstream) for edge in report.edges
                             if edge.upstream_id == r["entity_id"] and edge.watched == watched
                             and _compatible(edge.scope, r["scope"])]
        links.append(view)

    for view in links:
        key = entity_key(str(view.upstream_value).strip(" ."))
        same = [o for o in links if o is not view and o.dependent_id == view.dependent_id
                and o.attribute == view.attribute and entity_key(str(o.upstream_value).strip(" .")) == key]
        twins = [o for o in same if o.scope == view.scope]
        if twins:
            view.issues.append(Issue(DUPLICATE_LINK, WARNING,
                                     f"The same link is also recorded as {', '.join(f'M{o.memory_id}' for o in twins)}. "
                                     "One of them is enough: remove the extra one."))
        overlaps = [o for o in same if o.scope != view.scope and _compatible(o.scope, view.scope)]
        if overlaps:
            view.issues.append(Issue(OVERLAP, WARNING,
                                     f"{view.dependent} also depends on {view.upstream or view.upstream_value} for "
                                     f"its {view.type} in " + ", ".join(f"{where(o.scope)} [M{o.memory_id}]"
                                                                         for o in overlaps) +
                                     ". 'every environment' already includes each environment, so one of them "
                                     "may be redundant."))
        if view.followed and _reaches(by_downstream, view.upstream_id, view.dependent_id, view.watched):
            view.issues.append(Issue(LOOP, WARNING,
                                     f"{view.upstream} also depends, directly or through other subjects, on "
                                     f"{view.dependent} for its {view.type}. This is allowed: each change is "
                                     "followed once, and the subject that changed is never marked by its own "
                                     "change."))
        if view.followed and not view.upstream_values:
            view.issues.append(Issue(NO_UPSTREAM_VALUE, WARNING,
                                     f"{view.upstream} has no current {view.type} in {where(view.scope)}, so there "
                                     "is no value to watch until one is recorded."))
        if not view.broken and not view.covers:
            view.issues.append(Issue(NOTHING_TO_FLAG, WARNING,
                                     f"{view.dependent} has no current facts in {where(view.scope)} that a change "
                                     "could mark for revalidation (a link itself is never marked)."))
        waiting = pending_by.get((view.dependent_id, view.attribute))
        if waiting:
            view.issues.append(Issue(PENDING_REVIEW, WARNING,
                                     f"{waiting} claim{'s' if waiting != 1 else ''} about {view.dependent}'s "
                                     f"{attribute_label(view.attribute).lower()} wait{'s' if waiting == 1 else ''} "
                                     "in Things to review."))
        if view.flags:
            view.issues.append(Issue(CARRIES_CHANGE, INFO,
                                     "An upstream change reaches memories through this link: "
                                     + ", ".join(f"M{m}" for m in view.flags) + " need revalidation."))
    links.sort(key=lambda l: (entity_key(l.dependent), l.type, entity_key(str(l.upstream_value)), l.scope,
                              l.memory_id))
    pending_links = sum(n for (entity_id, attribute), n in pending_by.items() if is_dependency_attribute(attribute))
    return Inventory(links, past_links(conn), pending_links, report)


def past_links(conn) -> list:
    """Links that are no longer current, newest first, with how they ended. Reads only."""
    rows = conn.execute(
        db.MEMORY_SELECT + " WHERE m.status IN ('historical', 'corrected') ORDER BY m.superseded_at DESC, m.id DESC"
    ).fetchall()
    found = []
    for r in rows:
        if not is_dependency_attribute(r["attribute"]):
            continue
        d = conn.execute(
            "SELECT d.* FROM memory_history h JOIN decisions d ON d.id = h.decision_id WHERE h.memory_id = ? "
            "AND h.field = 'status' AND h.old_value = 'active' ORDER BY h.id DESC LIMIT 1", (r["id"],)).fetchone()
        how, replaced_by, explanation = "ended", None, ""
        if d is not None:
            explanation = d["explanation"]
            if (d["decision"], d["sub_type"]) == REMOVE_DECISION:
                how = "removed"
            elif (d["decision"], d["sub_type"]) == EDIT_DECISION:
                how, replaced_by = "edited", d["memory_id"]
            elif r["status"] == "corrected":
                how, replaced_by = "corrected", d["memory_id"]
            elif d["memory_id"] not in (None, r["id"]) and d["sub_type"] != "human_end":
                how, replaced_by = "replaced", d["memory_id"]
        found.append(PastLink(r["id"], r["entity_name"], r["attribute"], r["value"], r["scope"], r["status"],
                              r["superseded_at"], how, replaced_by, explanation))
    return found


# ---------------- checks shared by both actions ----------------

def check_explanation(explanation) -> str:
    """Why the link is edited or removed: required, plain, certain, and never instructions."""
    if explanation is not None and not isinstance(explanation, str):
        _refuse(INVALID_EXPLANATION, "The explanation must be text.")
    text = _clean(explanation)
    if not text:
        _refuse(INVALID_EXPLANATION, "Say why: what you checked, or what changed.")
    if any(unicodedata.category(ch).startswith("C") for ch in text):
        _refuse(INVALID_EXPLANATION, "The explanation contains a control character. Write it as plain text.")
    if len(re.findall(r"[^\W_]+", text)) < MIN_EXPLANATION_WORDS:
        _refuse(INVALID_EXPLANATION, f"The explanation is too short: say what you checked (at least "
                                     f"{MIN_EXPLANATION_WORDS} words).")
    if len(text) > MAX_EXPLANATION_CHARS:
        _refuse(INVALID_EXPLANATION, f"The explanation is {len(text):,} characters; the limit is "
                                     f"{MAX_EXPLANATION_CHARS:,}.")
    for match, problem, advice in ((signals.find_uncertainty(text), "sounds uncertain",
                                    "If you are not sure, leave the link as it is."),
                                   (signals.find_injection(text), "contains instruction-like text", "")):
        if match:
            word = match.group(0) if hasattr(match, "group") else match
            _refuse(INVALID_EXPLANATION, f"The explanation {problem} ('{word}'). {advice}".strip())
    return text


def _source(conn, source_name) -> tuple:
    try:
        return resolve_source(conn, source_name)
    except ItChangedRefused as exc:
        _refuse(UNTRUSTED_SOURCE, exc.message.replace("reports the change", "is making this change"))


def _link(conn, link_id, today: str):
    if not isinstance(link_id, int) or isinstance(link_id, bool):
        _refuse(NOT_ELIGIBLE, f"{link_id!r} is not a memory id.")
    row = db.get_memory(conn, link_id)
    if row is None:
        _refuse(NOT_ELIGIBLE, f"There is no memory M{link_id}.")
    if not is_dependency_attribute(row["attribute"]):
        _refuse(NOT_ELIGIBLE, f"M{link_id} is not a dependency link; only links are managed here.")
    if row["status"] != "active":
        _refuse(NOT_ELIGIBLE, f"M{link_id} is not a current link (it is {row['status'].replace('_', ' ')}), so "
                              "there is nothing to edit or remove.")
    if row["valid_from"] and row["valid_from"][:10] > today:
        _refuse(NOT_ELIGIBLE, f"M{link_id} starts on {row['valid_from'][:10]}, after today, so it cannot be ended "
                              "today.")
    return row


def _snapshot(row) -> tuple:
    return (row["id"], row["entity_name"], row["attribute"], row["value"], row["scope"], row["status"],
            row["valid_from"], row["valid_to"])


def _sentence(row) -> str:
    return dependency_form.sentence(row["entity_name"], str(row["value"]).strip(" ."), row["attribute"],
                                    row["scope"])


# ---------------- the plan ----------------

@dataclass(frozen=True)
class Forecast:
    before: tuple                 # it_changed.Flag, the whole impact state now
    after: tuple                  # the impact state after the operation (made on a disposable copy)
    impacts: tuple                # it_changed.MemoryImpact, every memory flagged before or after

    def structure(self) -> tuple:
        return tuple(f.structure() for f in self.after)

    def by_category(self) -> dict:
        found = {category: [] for category in CATEGORIES}
        for m in self.impacts:
            found[m.category].append(m)
        return found

    @property
    def changes_flags(self) -> bool:
        return any(m.category != "unchanged" for m in self.impacts)


@dataclass(frozen=True)
class ChangePlan:
    kind: str                     # edit | remove
    link_id: int
    link: tuple                   # _snapshot of the link when checked
    before: str                   # the link as a sentence
    after: Optional[str]          # the edited link as a sentence (None for a removal)
    claim: Optional[dict]         # the new link's structured claim (edit)
    text: str                     # the observation recorded
    explanation: str
    source: str
    trust: str
    new_source: bool
    state_token: str
    decision: Optional[tuple]     # the engine's decision for the new link on the copy (edit)
    forecast: Forecast
    notes: tuple
    digest: str = ""


def _digest(plan: ChangePlan) -> str:
    payload = [plan.kind, plan.link_id, list(plan.link), plan.before, plan.after, plan.claim, plan.text,
               plan.explanation, plan.source, plan.trust, plan.new_source, plan.state_token,
               list(plan.decision) if plan.decision else None, [list(s) for s in plan.forecast.structure()]]
    return hashlib.sha256(json.dumps(payload, sort_keys=True, default=repr).encode("utf-8")).hexdigest()


class _Unexpected(Exception):
    """The operation did not write exactly what it must. Raised inside the transaction: rolled back."""


def _close(conn, row, now: str) -> None:
    """The link stops being current (the first half of ending it)."""
    cur = conn.execute("UPDATE memories SET status = 'historical', valid_to = ?, superseded_at = ? "
                       "WHERE id = ? AND status = 'active'", (now[:10], now, row["id"]))
    if cur.rowcount != 1:
        raise _Unexpected(f"M{row['id']} was not current any more.")


def _record_end(conn, row, decision: tuple, explanation: str, observation_id: int, now: str, new_id=None) -> int:
    """The human decision and the two history rows for a closed link (the second half). Returns the decision id."""
    cur = conn.execute(
        "INSERT INTO decisions (observation_id, memory_id, related_memory_id, decision, sub_type, explanation, "
        "decided_by, created_at) VALUES (?, ?, ?, ?, ?, ?, 'human', ?)",
        (observation_id, new_id if new_id is not None else row["id"], row["id"] if new_id is not None else None,
         decision[0], decision[1], explanation, now))
    decision_id = cur.lastrowid
    change = "superseded" if new_id is not None else "ended"
    conn.execute("INSERT INTO memory_history (memory_id, decision_id, change, field, old_value, new_value, changed_at) "
                 "VALUES (?, ?, ?, 'status', 'active', 'historical', ?)", (row["id"], decision_id, change, now))
    conn.execute("INSERT INTO memory_history (memory_id, decision_id, change, field, old_value, new_value, changed_at) "
                 "VALUES (?, ?, ?, 'valid_to', ?, ?, ?)", (row["id"], decision_id, change, row["valid_to"], now[:10],
                                                           now))
    return decision_id


def _explain(kind: str, row, after: Optional[str], explanation: str, source: str) -> str:
    if kind == REMOVE:
        return (f"Removed by a person ({source}): {_sentence(row)[:-1]} [M{row['id']}] no longer holds. The link is "
                f"kept as history; no other memory was changed. Reason: {explanation}")
    return (f"Edited by a person ({source}): {_sentence(row)[:-1]} [M{row['id']}] is replaced by: {after[:-1]}. "
            f"The old link is kept as history; no other memory was changed. Reason: {explanation}")


def _apply(conn, plan_kind: str, row, claim, text: str, explanation: str, source: str, trust: str, now: str) -> dict:
    """The operation itself, on `conn` (a disposable copy, or the live transaction). Returns what it wrote."""
    if plan_kind == REMOVE:
        with conn:
            src = db.get_or_create_source(conn, source, trust)
            obs = conn.execute("INSERT INTO observations (text, source_id, observed_at, extraction_method) "
                               "VALUES (?, ?, ?, 'structured')", (text, src["id"], now)).lastrowid
            _close(conn, row, now)
            decision_id = _record_end(conn, row, REMOVE_DECISION, _explain(REMOVE, row, None, explanation, source),
                                      obs, now)
        return {"observation_id": obs, "decision_ids": (decision_id,), "new_id": None, "engine": None}
    with conn:                                 # the old link stops being current first, so the engine sees the
        _close(conn, row, now)                 # new one on its own (an environment change is not 'unclear')
    report = ingest(conn, text, source, trust, observed_at=now, demo_claims=[dict(claim)],
                    claims_method="structured", signal_text="")
    got = [(o.decision.decision, o.decision.sub_type, o.memory_id) for o in report.outcomes]
    if report.error or len(got) != 1:
        raise _Unexpected(report.error or f"the engine made {len(got)} decisions, not one")
    decision, sub_type, new_id = got[0]
    new = conn.execute("SELECT status, entity_id FROM memories WHERE id = ?", (new_id,)).fetchone()
    if decision != EXPECTED_NEW_LINK or new_id == row["id"] or new is None or new["status"] != "active":
        raise _Unexpected(f"{decision}/{sub_type}: {report.outcomes[0].decision.explanation}")
    with conn:
        decision_id = _record_end(conn, row, EDIT_DECISION, _explain(EDIT, row, dependency_form.sentence(
            claim["entity"], claim["value"], claim["attribute"], claim["scope"]), explanation, source),
            report.observation_id, now, new_id=new_id)
    return {"observation_id": report.observation_id, "decision_ids": (report.outcomes[0].decision_id, decision_id),
            "new_id": new_id, "engine": (decision, sub_type)}


def _forecast(conn, kind, row, claim, text, explanation, source, trust, now) -> tuple:
    """(Forecast, engine decision): the operation made on a disposable copy. The live database is only read."""
    before = flag_state(trace(conn))
    with _disposable_copy(conn) as copy:
        try:
            done = _apply(copy, kind, row, claim, text, explanation, source, trust, now)
        except _Unexpected as exc:
            _refuse(UNEXPECTED_DECISION, f"MemoryMesh would not record the edited link as a new current link "
                                         f"({exc}). Nothing was saved.")
        after = flag_state(trace(copy))
    return Forecast(before, after, compare_states(before, after)), done["engine"]


def _edit_inputs(conn, row, upstream, attribute, scope) -> tuple:
    """(claim, after sentence, notes) for the edited link, or DependencyChangeRefused."""
    attribute = row["attribute"] if attribute is None else attribute
    scope = row["scope"] if scope is None else scope
    if attribute is not None and not isinstance(attribute, str):
        _refuse(INVALID, f"Unsupported dependency type {attribute!r}.")
    checked = dependency_form.check(conn, row["entity_name"], upstream, attribute, scope, "")
    if not checked.ok:
        _refuse(INVALID, " ".join(checked.errors))
    claim = checked.claim
    same = conn.execute("SELECT id, value FROM memories WHERE entity_id = ? AND attribute = ? AND scope = ? "
                        "AND status = 'active' ORDER BY id", (row["entity_id"], claim["attribute"],
                                                               claim["scope"])).fetchall()
    key = value_key(claim["attribute"], claim["value"])
    if (claim["attribute"], claim["scope"], key) == (row["attribute"], row["scope"],
                                                     value_key(row["attribute"], row["value"])):
        _refuse(NO_CHANGE, f"That is the link as it is now (M{row['id']}). Change the upstream subject, the type "
                           "or the environment, or cancel.")
    twins = [r["id"] for r in same if r["id"] != row["id"] and value_key(claim["attribute"], r["value"]) == key]
    if twins:
        _refuse(DUPLICATE, f"{claim['entity']} already depends on {claim['value']} for its "
                           f"{type_label(claim['attribute'])} in {where(claim['scope'])} [M{twins[0]}]. Editing this "
                           f"link into it would record the same link twice. Remove M{row['id']} instead if it is "
                           "no longer needed.")
    after = dependency_form.sentence(claim["entity"], claim["value"], claim["attribute"], claim["scope"])
    notes = tuple(n for n in checked.notes if "already recorded" not in n)
    return claim, after, notes


def _removal_notes(conn, row) -> tuple:
    notes = []
    others = conn.execute("SELECT id, value, scope FROM memories WHERE entity_id = ? AND status = 'active' AND id != ? "
                          "AND attribute = ?", (row["entity_id"], row["id"], row["attribute"])).fetchall()
    if others:
        notes.append(f"{row['entity_name']}'s other {type_label(row['attribute'])} links stay: "
                     + ", ".join(f"{r['value']} ({where(r['scope'])}) [M{r['id']}]" for r in others) + ".")
    notes.append(f"{row['entity_name']} and {str(row['value']).strip(' .')} stay, with all their facts: only the link "
                 f"M{row['id']} ends. It is kept as history, with your reason.")
    return tuple(notes)


def _plan(conn, kind, link_id, upstream, attribute, scope, source_name, explanation, now) -> ChangePlan:
    row = _link(conn, link_id, now[:10])
    text_explanation = check_explanation(explanation)
    source, trust, new_source = _source(conn, source_name)
    claim, after, notes = None, None, ()
    if kind == EDIT:
        claim, after, notes = _edit_inputs(conn, row, upstream, attribute, scope)
        text = f"{after} It replaces an earlier link: {_sentence(row)} Reason: {text_explanation}"
    else:
        notes = _removal_notes(conn, row)
        text = f"{_sentence(row)[:-1]} no longer holds: the link is removed. Reason: {text_explanation}"
    token = state_token(conn)
    forecast, engine = _forecast(conn, kind, row, claim, text, text_explanation, source, trust, now)
    plan = ChangePlan(kind, link_id, _snapshot(row), _sentence(row), after, claim, text, text_explanation, source,
                      trust, new_source, token, engine, forecast, notes)
    return ChangePlan(**{**plan.__dict__, "digest": _digest(plan)})


def prepare_edit(conn, link_id: int, upstream, attribute=None, scope=None, source_name="",
                 explanation="") -> ChangePlan:
    """Check an edit of a current link and forecast it. Reads only. Raises DependencyChangeRefused.
    attribute / scope None keep the link's own."""
    return _plan(conn, EDIT, link_id, upstream, attribute, scope, source_name, explanation, db.now_iso())


def prepare_removal(conn, link_id: int, source_name="", explanation="") -> ChangePlan:
    """Check the removal of a current link and forecast it. Reads only. Raises DependencyChangeRefused."""
    return _plan(conn, REMOVE, link_id, None, None, None, source_name, explanation, db.now_iso())


# ---------------- the save ----------------

@dataclass
class ChangeOutcome:
    status: str
    message: str
    kind: Optional[str] = None
    link_id: Optional[int] = None
    saved: bool = False                   # True only after the transaction committed
    new_link_id: Optional[int] = None
    at: Optional[str] = None
    observation_id: Optional[int] = None
    decision_ids: tuple = ()
    impacts: tuple = ()                   # it_changed.MemoryImpact, measured inside the transaction
    forecast_matched: Optional[bool] = None

    @property
    def ok(self) -> bool:
        return self.status in (EDITED, REMOVED)


TABLES = ("observations", "memories", "evidence", "decisions", "memory_history")


def _counts(conn) -> dict:
    return {t: conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for t in TABLES}


def _expected_delta(kind: str) -> dict:
    if kind == REMOVE:
        return {"observations": 1, "memories": 0, "evidence": 0, "decisions": 1, "memory_history": 2}
    return {"observations": 1, "memories": 1, "evidence": 1, "decisions": 2, "memory_history": 3}


def _verify(conn, plan: ChangePlan, done: dict, before: dict) -> None:
    after = _counts(conn)
    delta = {t: after[t] - before[t] for t in TABLES}
    if delta != _expected_delta(plan.kind):
        raise _Unexpected(f"the rows written were {delta}")
    old = conn.execute("SELECT status, value, attribute, scope FROM memories WHERE id = ?", (plan.link_id,)).fetchone()
    if old["status"] != "historical":
        raise _Unexpected(f"M{plan.link_id} is {old['status']}")
    if plan.kind == EDIT:
        new = db.get_memory(conn, done["new_id"])
        claim = plan.claim
        if (new["status"], new["entity_name"], new["attribute"], new["value"], new["scope"]) != \
                ("active", claim["entity"], claim["attribute"], claim["value"], claim["scope"]):
            raise _Unexpected(f"the new link M{done['new_id']} is not the one checked")
        if done["engine"] != plan.decision:
            raise _Unexpected(f"the engine decided {done['engine']}, not {plan.decision}")


def _current(conn, plan: ChangePlan, now: str) -> ChangePlan:
    """Everything checked again at the time of the save; the fresh plan must be the plan that was shown."""
    if state_token(conn) != plan.state_token:
        _refuse(STALE, "Memory changed after this was checked (another save, review or change). Nothing was saved; "
                       "check it again.")
    claim = plan.claim or {}
    fresh = _plan(conn, plan.kind, plan.link_id, claim.get("value"), claim.get("attribute"), claim.get("scope"),
                  plan.source, plan.explanation, now)
    if (fresh.link, fresh.claim, fresh.text, fresh.source, fresh.trust, fresh.new_source, fresh.decision) != \
            (plan.link, plan.claim, plan.text, plan.source, plan.trust, plan.new_source, plan.decision):
        _refuse(STALE, "The link or its source changed after this was checked. Nothing was saved; check it again.")
    if fresh.forecast.structure() != plan.forecast.structure():
        _refuse(STALE, "What this would mark for revalidation is no longer what was shown. Nothing was saved; check "
                       "it again.")
    return fresh


def _summary(plan: ChangePlan, impacts: tuple) -> str:
    groups = defaultdict(list)
    for m in impacts:
        groups[m.category].append(f"M{m.memory_id}")
    parts = []
    if groups.get("new"):
        parts.append(f"now needs revalidation: {', '.join(groups['new'])}")
    if groups.get("another_reason") or groups.get("reason_changed"):
        parts.append(f"reasons changed: {', '.join(groups['another_reason'] + groups['reason_changed'])}")
    if groups.get("cleared"):
        parts.append(f"no longer flagged: {', '.join(groups['cleared'])}")
    return ("; ".join(parts) + ".") if parts else "No memory's revalidation state changed."


def commit_change(open_writer: Callable, plan: ChangePlan) -> ChangeOutcome:
    """Save a checked edit or removal: all of it, once, or nothing. Never reports success before the commit."""
    link_id = getattr(plan, "link_id", None)
    kind = getattr(plan, "kind", None)

    def refused(status, message):
        return ChangeOutcome(status, message, kind, link_id)

    if not isinstance(plan, ChangePlan) or plan.digest != _digest(plan):
        return refused(STALE, "This change was altered after it was checked. Nothing was saved; check it again.")
    try:
        with open_writer() as writer:
            if writer.in_transaction:          # never fold someone else's unfinished transaction into this one
                return refused(FAILED, "The write connection already has an unfinished transaction. Nothing was "
                                       "saved.")
            now = db.now_iso()
            _current(writer, plan, now)                               # outside the transaction: a fresh forecast
            writer.execute("BEGIN IMMEDIATE")
            try:
                conn = _OneTransaction(writer)
                if state_token(conn) != plan.state_token:
                    _refuse(STALE, "Memory changed while this was being saved. Nothing was saved; check it again.")
                row = _link(conn, plan.link_id, now[:10])
                if _snapshot(row) != plan.link:
                    _refuse(STALE, f"M{plan.link_id} changed after it was checked. Nothing was saved.")
                before_counts = _counts(conn)
                before_flags = flag_state(trace(conn))
                done = _apply(conn, plan.kind, row, plan.claim, plan.text, plan.explanation, plan.source,
                              plan.trust, now)
                _verify(conn, plan, done, before_counts)
                after_flags = flag_state(trace(conn))
                if tuple(f.structure() for f in after_flags) != plan.forecast.structure():
                    _refuse(STALE, "What this marks for revalidation differs from what was shown. It was rolled "
                                   "back: nothing was saved; check it again.")
                writer.commit()
            finally:
                if writer.in_transaction:
                    writer.rollback()
    except DependencyChangeRefused as exc:
        return refused(exc.status, exc.message)
    except _Unexpected as exc:
        return refused(FAILED, f"The change was not written as expected ({exc}). It was rolled back: nothing was "
                               "saved.")
    except sqlite3.Error as exc:
        return refused(FAILED, f"Nothing was saved: the database failed ({exc}). It was rolled back completely.")
    impacts = compare_states(before_flags, after_flags)
    if plan.kind == REMOVE:
        message = f"Removed: {plan.before[:-1]} [M{plan.link_id}]. It is kept as history. {_summary(plan, impacts)}"
        status = REMOVED
    else:
        message = (f"Edited: {plan.after[:-1]} [M{done['new_id']}] replaces M{plan.link_id}, which is kept as "
                   f"history. {_summary(plan, impacts)}")
        status = EDITED
    return ChangeOutcome(status, message, plan.kind, plan.link_id, True, done["new_id"], now,
                         done["observation_id"], done["decision_ids"], impacts,
                         tuple(f.structure() for f in after_flags) == plan.forecast.structure())
