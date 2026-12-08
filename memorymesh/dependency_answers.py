"""Dependency questions for Ask (Stage 4G): fixed-template answers about the 'depends on' links in memory.

Question types (Query.intent), recognised by classify() only when a question uses dependency wording; every other
question is parsed and answered exactly as before:
  depends_on        What does App Nimbus depend on?            the subject's own links, upstream
  dependents        Which applications depend on Server Orion?  the links that name the subject, downstream
  dependency_chain  Show the full dependency chain for App Ledger
  impact            What would be affected if Server Orion's Python version changed?
  indirect          Which memories depend indirectly on Server Orion's Python version?
  revalidation      Why does App Nimbus need revalidation?
  dependency_links  Which dependencies are currently active?
  past_links        Which dependency links were removed or edited?

Everything is read from memory through the existing modules, never invented and never written:
  dependency_impact.find_impacts()  current links (edges), ignored links and their reasons, revalidation reasons;
  dependency_impact.reach_if_changed()  what a change would reach (the engine's own traversal, nothing stored);
  graph.dependency_chain()           multi-hop chains, loop-safe;
  dependency_manage.past_links()     removed, edited, ended, corrected and replaced links.
Only current (active) links whose upstream is a known subject are followed. Ignored links (a subject depending on
itself, or naming no known subject) and links waiting for review are listed apart and never counted as current.

Environments follow the impact engine's rule (dependency_impact._compatible: equal, or either is 'general', shown as
'every environment') and only in these answers. One environment named: only links and values that hold there.
Two or more named: nothing is filtered and every link says its environment.

Every value from memory or from the question goes through `escape`, as in retrieval.build_answer(); every memory
an answer names is cited [M#] and returned in Answer.facts, so the Ask page's support table and evidence panel show
it. Long lists stop after MAX_LINES and say how many were left out.
"""
import re
from types import SimpleNamespace

from . import db
from .dependency_impact import _compatible, find_impacts, reach_if_changed
from .dependency_manage import past_links, type_label, where
from .graph import UPSTREAM, dependency_chain
from .normalize import attribute_label, entity_key, is_dependency_attribute, upstream_attribute

DEPENDS_ON, DEPENDENTS, CHAIN = "depends_on", "dependents", "dependency_chain"
IMPACT, INDIRECT, WHY = "impact", "indirect", "revalidation"
LINKS, PAST = "dependency_links", "past_links"
INTENTS = (DEPENDS_ON, DEPENDENTS, CHAIN, IMPACT, INDIRECT, WHY, LINKS, PAST)
NEEDS_SUBJECT = (DEPENDS_ON, DEPENDENTS, CHAIN, IMPACT, INDIRECT)
MAX_LINES = 40

_VERB = re.compile(r"\b(depend|depends|depended|depending|dependent|rely|relies|relied|relying|reliant)\b")
_WORDING = re.compile(r"\b(depend\w*|rely|relies|relied|relying|reliant|revalidat\w*)\b")
_IMPACT = re.compile(r"\b(affected|affect|affects|impact|impacts|impacted|break|breaks)\b")
_HYPOTHETICAL = re.compile(r"\b(if|when|would|could|might)\b")
_LINKS = re.compile(r"\blinks?\b")
_LINK_LIST = re.compile(r"\b(which|what|all|list|show|current|currently|active|removed|deleted|edited|ended)\b")
_PAST = re.compile(r"\b(removed|deleted|edited|ended|past|former|previous|old)\b")
_CHAIN = re.compile(r"\b(chain|tree|full|whole|entire|transitive|transitively)\b")
_INDIRECT = re.compile(r"\b(indirect|indirectly|transitive|transitively)\b")
_WHY = re.compile(r"\b(revalidat\w*|out of date|outdated|flagged)\b")


def classify(lowered: str, subjects: list, subject_at: int = None):
    """The dependency question type of a lowered question, or None when it uses no dependency wording (it is then
    left to the ordinary question types). `subjects`: the known subjects it names; `subject_at`: where the first
    one starts in `lowered` (whitespace, hyphens and underscores read as single spaces)."""
    impact = bool(_IMPACT.search(lowered) and _HYPOTHETICAL.search(lowered))
    links = bool(_LINKS.search(lowered) and _LINK_LIST.search(lowered))
    if not (_WORDING.search(lowered) or impact or links):
        return None
    if _PAST.search(lowered) and (links or re.search(r"\bdependenc(y|ies)\b", lowered)):
        return PAST
    if _WHY.search(lowered):
        return WHY
    if _INDIRECT.search(lowered):
        return INDIRECT
    if impact:
        return IMPACT
    if _CHAIN.search(lowered):
        return CHAIN
    if re.search(r"\bdependents\b|\bwho\b.*\b(depends?|relies|rely)\b", lowered):
        return DEPENDENTS
    verb = _VERB.search(lowered)
    if verb and subjects and subject_at is not None and subject_at > verb.start():
        return DEPENDENTS                                 # '... depend on Server Orion': the subject is upstream
    if not subjects and (links or re.search(r"\bdependenc(y|ies)\b", lowered)):
        return LINKS
    return DEPENDS_ON


# ---------------- reading memory ----------------

class _Memory:
    """What one answer needs, read once: current rows, links, ignored links, pending links, one detection."""

    def __init__(self, conn):
        self.conn = conn
        self.report = find_impacts(conn)
        self.active = conn.execute(db.MEMORY_SELECT + " WHERE m.status = 'active' ORDER BY m.id").fetchall()
        self.pending = [r for r in conn.execute(db.MEMORY_SELECT + " WHERE m.status = 'pending_review' ORDER BY m.id")
                        if is_dependency_attribute(r["attribute"])]
        self.ids = {r["name"]: r["id"] for r in conn.execute("SELECT id, name FROM entities")}

    def upstream_values(self, edge):
        """Current values of the watched attribute of the edge's upstream, in an environment compatible with it."""
        return [r for r in self.active if r["entity_id"] == edge.upstream_id and r["attribute"] == edge.watched
                and _compatible(r["scope"], edge.scope)]

    def values(self, entity_id, attribute):
        return [r for r in self.active if r["entity_id"] == entity_id and r["attribute"] == attribute]

    def rows(self, ids) -> list:
        ids = list(dict.fromkeys(i for i in ids if i is not None))
        if not ids:
            return []
        found = {r["id"]: r for r in self.conn.execute(
            db.MEMORY_SELECT + f" WHERE m.id IN ({', '.join('?' * len(ids))})", ids)}
        return [found[i] for i in ids if i in found]


def _keep(scope_of_link: str, scopes: list) -> bool:
    return len(scopes) != 1 or _compatible(scope_of_link, scopes[0])


def _edges(memory, q, **match) -> list:
    """The current links matching `match` (downstream_id / upstream_id), the question's attribute and environment."""
    found = []
    for edge in memory.report.edges:
        if any(getattr(edge, k) != v for k, v in match.items()):
            continue
        if q.attribute and edge.watched != q.attribute:
            continue
        if _keep(edge.scope, q.scopes):
            found.append(edge)
    return found


def _capped(lines: list) -> list:
    if len(lines) <= MAX_LINES:
        return lines
    return lines[:MAX_LINES] + [f"- … and {len(lines) - MAX_LINES} more not shown. Ask about one subject, one "
                                "environment or one attribute to see fewer."]


def _scope_note(q, e) -> str:
    if len(q.scopes) == 1:
        return f" in {e(q.scopes[0])}"
    return ""


def _scopes_line(q, e) -> list:
    if len(q.scopes) > 1:
        return [f"(You named {' and '.join(e(s) for s in q.scopes)}: nothing is filtered, and each link says "
                f"which environment it holds in; 'every environment' holds in all of them.)"]
    if len(q.scopes) == 1:
        return [f"(Only links that hold in {e(q.scopes[0])}: its own and those for every environment.)"]
    return []


def _link(edge, e) -> str:
    return (f"{e(edge.downstream)} depends on **{e(edge.upstream)}** for its {e(type_label(edge.attribute))} in "
            f"{e(where(edge.scope))} [M{edge.memory_id}]")


def _values_text(memory, edge, e) -> tuple:
    values = memory.upstream_values(edge)
    if not values:
        return (f"; no current {e(type_label(edge.attribute))} is recorded for {e(edge.upstream)} in "
                f"{e(where(edge.scope))}", [])
    shown = ", ".join(f"**{e(v['value'])}** ({e(where(v['scope']))}) [M{v['id']}]" for v in values)
    return f"; {e(edge.upstream)}'s current {e(type_label(edge.attribute))}: {shown}", [v["id"] for v in values]


def _ignored_lines(items, e) -> list:
    return [f"- [M{i.memory_id}] {e(i.entity)} · {e(attribute_label(i.attribute))} = {e(i.value)}: not followed. "
            f"{e(i.reason)}" for i in items]


def _pending_lines(rows, e) -> list:
    return [f"- [M{r['id']}] {e(r['entity_name'])} depends on {e(r['value'])} for its "
            f"{e(type_label(r['attribute']))} in {e(where(r['scope']))}: waiting for review, not counted as current"
            for r in rows]


def _answer(memory, text, ids, q):
    from .retrieval import Answer
    return Answer(text, memory.rows(ids), q)


# ---------------- answers ----------------

def answer(conn, q, escape):
    """The Answer to a dependency question (q.intent in INTENTS). Reads only."""
    from .retrieval import Answer
    e = escape
    if q.intent in NEEDS_SUBJECT and not q.entity:
        names = sorted({edge.downstream for edge in find_impacts(conn).edges})
        if not names:
            return Answer("No current dependency is recorded in this memory, so there is nothing to follow.", [], q)
        return Answer("Which subject do you mean? Name one, for example: "
                      f"'What does {e(names[0])} depend on?' or 'What depends on {e(names[0])}?'", [], q)
    memory = _Memory(conn)
    return {DEPENDS_ON: _depends_on, DEPENDENTS: _dependents, CHAIN: _chain, IMPACT: _impact, INDIRECT: _impact,
            WHY: _why, LINKS: _links, PAST: _past}[q.intent](memory, q, e)


def _depends_on(memory, q, e):
    subject_id = memory.ids.get(q.entity)
    edges = _edges(memory, q, downstream_id=subject_id)
    ignored = [i for i in memory.report.ignored if i.entity == q.entity and _keep(_scope_of(memory, i), q.scopes)
               and (not q.attribute or upstream_attribute(i.attribute) == q.attribute)]
    pending = [r for r in memory.pending if r["entity_id"] == subject_id and _keep(r["scope"], q.scopes)
               and (not q.attribute or upstream_attribute(r["attribute"]) == q.attribute)]
    ids, lines = [], []
    for edge in edges:
        text, value_ids = _values_text(memory, edge, e)
        lines.append(f"- {_link(edge, e)}{text}")
        ids += [edge.memory_id] + value_ids
    what = f" for its {e(attribute_label(q.attribute))}" if q.attribute else ""
    if lines:
        text = f"{e(q.entity)} depends on{_scope_note(q, e)}:\n" + "\n".join(_capped(lines))
    else:
        text = f"No current dependency of {e(q.entity)}{what} is recorded{_scope_note(q, e)}."
        past = [p for p in past_links(memory.conn) if p.dependent == q.entity]
        if past:
            text += (f" {len(past)} past link{'s are' if len(past) != 1 else ' is'} kept as history: ask "
                     f"'Which dependency links of {e(q.entity)} were removed or edited?'")
    other = [s for s in q.entities if s != q.entity]
    if other:
        text += "\n\n" + _verdict(memory, q, subject_id, other[0], e, ids)
    if ignored:
        text += "\n\nRecorded but not followed:\n" + "\n".join(_ignored_lines(ignored, e))
        ids += [i.memory_id for i in ignored]
    if pending:
        text += "\n\nWaiting for review:\n" + "\n".join(_pending_lines(pending, e))
        ids += [r["id"] for r in pending]
    text += "".join("\n\n" + line for line in _scopes_line(q, e))
    return _answer(memory, text, ids, q)


def _scope_of(memory, item) -> str:
    rows = memory.rows([item.memory_id])
    return rows[0]["scope"] if rows else "general"


def _chain_of(memory, q, subject_id) -> dict:
    edges = SimpleNamespace(edges=_edges(memory, q))
    return dependency_chain(edges, subject_id)


def _verdict(memory, q, subject_id, other, e, ids) -> str:
    """Does the subject depend on the other subject it names, directly or through others?"""
    other_id = memory.ids.get(other)
    direct = [edge for edge in _edges(memory, q, downstream_id=subject_id, upstream_id=other_id)]
    if direct:
        ids += [edge.memory_id for edge in direct]
        return f"Yes: {e(q.entity)} depends on {e(other)} directly " + ", ".join(f"[M{d.memory_id}]" for d in direct) + "."
    found = _chain_of(memory, q, subject_id).get(other_id)
    if found and found[0] == UPSTREAM:
        return (f"Yes, indirectly: {e(other)} is {found[1]} hops upstream of {e(q.entity)}. Ask for the dependency "
                f"chain of {e(q.entity)} to see every link.")
    return f"No current dependency of {e(q.entity)} on {e(other)} is recorded{_scope_note(q, e)}."


def _dependents(memory, q, e):
    subject_id = memory.ids.get(q.entity)
    edges = _edges(memory, q, upstream_id=subject_id)
    lines, ids = [], []
    for edge in edges:
        lines.append(f"- **{e(edge.downstream)}** depends on {e(edge.upstream)} for its "
                     f"{e(type_label(edge.attribute))} in {e(where(edge.scope))} [M{edge.memory_id}]")
        ids.append(edge.memory_id)
    if not lines:
        text = f"No current dependency on {e(q.entity)} is recorded{_scope_note(q, e)}."
    else:
        text = f"These depend directly on {e(q.entity)}{_scope_note(q, e)}:\n" + "\n".join(_capped(lines))
        chain = _named_chain(memory, q, subject_id)
        indirect = sorted((h, name) for name, (d, h) in chain.items() if d != UPSTREAM and h > 1)
        if indirect:
            text += ("\n\nThrough them, indirectly: " + ", ".join(f"{e(n)} ({h} hops)" for h, n in indirect)
                     + f". Ask for the dependency chain of {e(q.entity)} to see every link.")
    pending = [r for r in memory.pending if entity_key(str(r["value"]).strip(" .")) == entity_key(q.entity)
               and _keep(r["scope"], q.scopes)]
    if pending:
        text += "\n\nWaiting for review:\n" + "\n".join(_pending_lines(pending, e))
        ids += [r["id"] for r in pending]
    text += "".join("\n\n" + line for line in _scopes_line(q, e))
    return _answer(memory, text, ids, q)


def _named_chain(memory, q, subject_id) -> dict:
    names = {i: n for n, i in memory.ids.items()}
    return {names[i]: found for i, found in _chain_of(memory, q, subject_id).items()}


def _chain(memory, q, e):
    subject_id = memory.ids.get(q.entity)
    chain = _chain_of(memory, q, subject_id)
    names = {i: n for n, i in memory.ids.items()}
    ups = sorted((h, names[i], i) for i, (d, h) in chain.items() if d == UPSTREAM)
    downs = sorted((h, names[i], i) for i, (d, h) in chain.items() if d != UPSTREAM)
    if not chain:
        return _answer(memory, f"{e(q.entity)} has no current dependency link in either direction"
                               f"{_scope_note(q, e)}.", [], q)
    up_ids, down_ids = {subject_id} | {i for _, _, i in ups}, {subject_id} | {i for _, _, i in downs}
    edges = _edges(memory, q)
    up_links = [x for x in edges if x.downstream_id in up_ids and x.upstream_id in up_ids - {subject_id}]
    down_links = [x for x in edges if x.upstream_id in down_ids and x.downstream_id in down_ids - {subject_id}]

    def hops(items):
        return ", ".join(f"{e(n)} ({h} hop{'s' if h != 1 else ''})" for h, n, _ in items) or "nothing"

    kind = f"for its {e(attribute_label(q.attribute))}" if q.attribute else "of every kind"
    text = (f"Dependency chain of {e(q.entity)} (current links {kind}{_scope_note(q, e)}):\n"
            f"- It depends on: {hops(ups)}\n- Depend on it: {hops(downs)}")
    ids = []
    if up_links:
        text += "\n\nLinks upstream:\n" + "\n".join(_capped([f"- {_link(x, e)}" for x in up_links]))
        ids += [x.memory_id for x in up_links]
    if down_links:
        text += "\n\nLinks downstream:\n" + "\n".join(_capped([f"- {_link(x, e)}" for x in down_links]))
        ids += [x.memory_id for x in down_links]
    if not q.attribute:
        text += ("\n\n(Links of every kind are followed here. A change only travels along links for the same "
                 "attribute: ask, for example, 'What would be affected if "
                 f"{e(q.entity)}'s Python version changed?')")
    text += "".join("\n\n" + line for line in _scopes_line(q, e))
    return _answer(memory, text, ids, q)


def _impact(memory, q, e):
    subject_id = memory.ids.get(q.entity)
    watching = _edges(SimpleNamespace(report=memory.report), SimpleNamespace(attribute=None, scopes=q.scopes),
                      upstream_id=subject_id)
    attribute = q.attribute
    if attribute is None:
        watched = sorted({x.watched for x in watching})
        if not watched:
            return _answer(memory, f"No current dependency link relies on anything of {e(q.entity)}"
                                   f"{_scope_note(q, e)}, so a change to it would reach nothing.", [], q)
        if len(watched) > 1:
            return _answer(memory, f"Which value of {e(q.entity)} do you mean? Links rely on its "
                                   + " and ".join(e(attribute_label(a)) for a in watched) + ".", [], q)
        attribute = watched[0]
    label = e(attribute_label(attribute))
    values = [v for v in memory.values(subject_id, attribute) if _keep(v["scope"], q.scopes)]
    if not values:
        direct = [x for x in watching if x.watched == attribute]
        text = (f"{e(q.entity)} has no current {label} recorded{_scope_note(q, e)}, so there is no value whose "
                "change could be followed.")
        if direct:
            text += "\n\nThese links rely on it:\n" + "\n".join(f"- {_link(x, e)}" for x in direct)
        return _answer(memory, text, [x.memory_id for x in direct], q)
    edges = [x for x in memory.report.edges]
    blocks, ids = [], []
    for value in values:
        reached = reach_if_changed(memory.conn, subject_id, attribute, value["scope"], value["id"], edges)
        if q.intent == INDIRECT:
            direct_count = sum(1 for r in reached if r.hops == 1)
            reached = [r for r in reached if r.hops > 1]
        head = (f"If {e(q.entity)}'s {label} in {e(where(value['scope']))} changed (now **{e(value['value'])}** "
                f"[M{value['id']}])")
        ids.append(value["id"])
        if not reached:
            what = "no memory would be reached only indirectly" if q.intent == INDIRECT else \
                "no current memory would need revalidation: no current link in a compatible environment relies on it"
            blocks.append(f"{head}, {what}.")
        else:
            lines = []
            for r in reached:
                links = ", ".join(f"[M{i}]" for i in r.dependency_ids)
                lines.append(f"- {e(r.entity)} · {e(attribute_label(r.attribute))} = **{e(r.value)}** "
                             f"({e(where(r.scope))}) [M{r.memory_id}], through {' → '.join(e(p) for p in r.path)} "
                             f"({r.hops} hop{'s' if r.hops != 1 else ''}; link{'s' if r.hops != 1 else ''} {links})")
                ids += [r.memory_id] + list(r.dependency_ids)
            verb = "these memories depend on it only indirectly and" if q.intent == INDIRECT else "these current memories"
            blocks.append(f"{head}, {verb} would need revalidation:\n" + "\n".join(_capped(lines)))
        if q.intent == INDIRECT and direct_count:
            blocks[-1] += (f"\n({direct_count} more depend{'s' if direct_count == 1 else ''} on it directly: ask "
                           f"'What would be affected if "
                           f"{e(q.entity)}'s {label} changed?')")
    text = "\n\n".join(blocks) + (
        f"\n\nThis is a forecast from the recorded links; nothing is changed. Every hop must rely on the same "
        f"{label}, and a link for one environment only carries changes from that environment.")
    return _answer(memory, text, ids, q)


def _why(memory, q, e):
    reasons = memory.report.reasons()
    flagged = {i.memory_id: i for i in memory.report.impacts}
    if q.entity:
        subject_id = memory.ids.get(q.entity)
        memory_ids = [r["id"] for r in memory.active if r["entity_id"] == subject_id and r["id"] in reasons
                      and _keep(r["scope"], q.scopes)]
    else:
        memory_ids = sorted(m for m in reasons if _keep(flagged[m].scope, q.scopes))
    if not memory_ids:
        if q.entity and not _edges(memory, SimpleNamespace(attribute=None, scopes=q.scopes),
                                   downstream_id=memory.ids.get(q.entity)):
            return _answer(memory, f"{e(q.entity)} has no current dependency, so no upstream change can mark it "
                                   "for revalidation.", [], q)
        who = e(q.entity) if q.entity else "this memory"
        return _answer(memory, f"Nothing about {who} needs revalidation now{_scope_note(q, e)}: no upstream change "
                               "reaches it after it was last confirmed.", [], q)
    rows = {r["id"]: r for r in memory.rows(memory_ids)}
    lines, ids = [], []
    for memory_id in memory_ids:
        r = rows[memory_id]
        lines.append(f"- {e(r['entity_name'])} · {e(attribute_label(r['attribute']))} = **{e(r['value'])}** "
                     f"({e(where(r['scope']))}) [M{memory_id}]:")
        lines += [f"    - {e(reason)}" for reason in reasons[memory_id]]
        ids.append(memory_id)
        for impact in memory.report.impacts:
            if impact.memory_id == memory_id:
                links = ", ".join(f"[M{i}]" for i in impact.dependency_ids)
                lines.append(f"    - Path: {' → '.join(e(p) for p in impact.path)} ({impact.hops} "
                             f"hop{'s' if impact.hops != 1 else ''}; link{'s' if impact.hops != 1 else ''} {links})")
                ids += list(impact.dependency_ids) + [impact.change.memory_id, impact.change.new_memory_id]
    who = e(q.entity) if q.entity else "Memory"
    text = (f"{who} needs revalidation{_scope_note(q, e)} because something it depends on changed after it was "
            "last confirmed:\n" + "\n".join(_capped(lines)) +
            "\n\nNothing was changed automatically. Confirm each memory, record what changed, or review it later "
            "on Impact & revalidation.")
    return _answer(memory, text, ids, q)


def _links(memory, q, e):
    edges = _edges(memory, q)
    ignored = [i for i in memory.report.ignored if _keep(_scope_of(memory, i), q.scopes)
               and (not q.attribute or upstream_attribute(i.attribute) == q.attribute)]
    pending = [r for r in memory.pending if _keep(r["scope"], q.scopes)
               and (not q.attribute or upstream_attribute(r["attribute"]) == q.attribute)]
    if not (edges or ignored or pending):
        return _answer(memory, f"No dependency link is recorded{_scope_note(q, e)}.", [], q)
    ids = [x.memory_id for x in edges]
    text = (f"{len(edges)} current dependency link{'s' if len(edges) != 1 else ''}{_scope_note(q, e)}, followed "
            "when something changes:\n" + ("\n".join(_capped([f"- {_link(x, e)}" for x in edges])) or "- none"))
    if ignored:
        text += "\n\nRecorded but not followed:\n" + "\n".join(_capped(_ignored_lines(ignored, e)))
        ids += [i.memory_id for i in ignored]
    if pending:
        text += "\n\nWaiting for review:\n" + "\n".join(_capped(_pending_lines(pending, e)))
        ids += [r["id"] for r in pending]
    text += "".join("\n\n" + line for line in _scopes_line(q, e))
    return _answer(memory, text, ids, q)


HOW = {"removed": "removed by a person", "edited": "edited by a person", "ended": "ended in review",
       "corrected": "corrected", "replaced": "replaced"}


def _past(memory, q, e):
    lowered = q.question.lower()
    kinds = [k for k in ("removed", "edited") if re.search(rf"\b{k}\b", lowered)
             or (k == "removed" and re.search(r"\bdeleted\b", lowered))]
    links = [p for p in past_links(memory.conn) if (not kinds or p.how in kinds) and _keep(p.scope, q.scopes)
             and (not q.attribute or upstream_attribute(p.attribute) == q.attribute)
             and (not q.entity or p.dependent == q.entity
                  or entity_key(str(p.upstream_value).strip(" .")) == entity_key(q.entity))]
    which = f"were {' or '.join(kinds)}" if kinds else "are no longer current"
    about = f" involving {e(q.entity)}" if q.entity else ""
    if not links:
        return _answer(memory, f"No dependency link{about} was {' or '.join(kinds)}{_scope_note(q, e)}." if kinds
                       else f"No dependency link{about} has stopped being current{_scope_note(q, e)}.", [], q)
    lines, ids = [], []
    for p in links:
        when = f" on {e(p.ended_at[:10])}" if p.ended_at else ""
        then = f", now [M{p.replaced_by}]" if p.replaced_by else ""
        why = f": “{e(p.explanation)}”" if p.explanation else ""
        lines.append(f"- [M{p.memory_id}] {e(p.dependent)} depended on {e(p.upstream_value)} for its "
                     f"{e(type_label(p.attribute))} in {e(where(p.scope))}; {HOW.get(p.how, e(p.how))}{when}{then}{why}")
        ids += [p.memory_id, p.replaced_by]
    text = (f"Dependency links{about} that {which}{_scope_note(q, e)} (newest first; kept as history, never "
            "followed):\n" + "\n".join(_capped(lines)))
    return _answer(memory, text, ids, q)
