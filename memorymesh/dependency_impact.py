"""Which memories may need revalidation because something they depend on changed.

A dependency is an ordinary active memory (see normalize.DEPENDENCY_ATTRIBUTES):
    App Nimbus · depends_on_python_version = Server Orion
means App Nimbus relies on Server Orion's Python version. When Server Orion's Python version changes,
App Nimbus's current memories may no longer hold, so they are flagged for revalidation. Nothing is
changed: this module only reads, and a flag is a reason shown to a person.

Rules (each is tested):
  * Changes. An upstream change is a memory that stopped being current, as written in memory_history:
    superseded (replaced), refined, corrected, or ended by a reviewer. A date correction is not a
    change of value, so it flags nothing.
  * Attribute-specific. A change to an upstream attribute only follows dependencies that watch that
    attribute: a database-host change never flags a Python-version dependency.
  * Multi-hop. If App Ledger depends on App Nimbus's Python version and App Nimbus depends on Server
    Orion's, a change to Server Orion's Python version reaches App Ledger through App Nimbus. Every hop
    must watch the changed attribute.
  * What is flagged. Every active memory of an affected entity, except its own dependency records
    (they describe the link, not a fact that the change could have made wrong) and one-off events.
  * Scopes. A dependency in one environment only carries changes from the same environment; 'general'
    (no environment) matches every environment.
  * Only active dependencies count. Historical, corrected, rejected and pending dependency records
    create no edge.
  * Self-dependencies (an entity depending on itself) are ignored and reported as ignored.
  * Cycles. Each change is traced breadth-first with a visited set: an entity is reached at most once,
    by the shortest path, and the entity that changed is never flagged by its own change.
  * Confirmation. A memory is flagged only if the change happened after it was last confirmed: when it
    was recorded, its newest supporting evidence from a source that is not unverified, or a reviewer
    accepting it. New confirming evidence on one memory clears only that memory's flag; an unverified
    source repeating the value, or a contradicting claim, clears nothing.
  * Reach. Each entity is reached once per change, by its shortest path; if two paths to it carry
    different environments, the shortest one decides which of its memories are flagged.

Times are compared as stored. Notes carry the date they were received; reviewer actions carry the real
time of the review, so a change made in review counts from the moment it was made.

trace(conn) follows exactly the same traversal as find_impacts() (one shared function, _traverse) and
also keeps what find_impacts() skips: a memory the change reached that was confirmed at or after the
change. Those are reported, never stored: 'revalidated' when it was recorded before the change and
confirmed again since (supporting evidence from a source that is not unverified, or a reviewer accepting
it), and 'recorded after' when the memory itself was only recorded at or after the change. Each comes with
the confirmations the database actually holds; nothing is invented. find_impacts() passes no callback, so
its result, its order and its queries are the same as before.

reach_if_changed() answers "what would a change reach?" (Ask, Stage 4G) with the same traversal: one hypothetical
change of a subject's attribute in an environment, dated WHAT_IF_TIME. Nothing is stored and no stored change is
involved.
"""
from collections import defaultdict, deque
from dataclasses import dataclass, field

from . import confidence
from .normalize import attribute_kind, attribute_label, entity_key, is_dependency_attribute, upstream_attribute

CHANGE_WORDS = {"superseded": "changed", "refined": "was refined", "corrected": "was corrected",
                "ended": "ended"}


@dataclass
class DependencyEdge:
    memory_id: int                # the active dependency memory
    downstream_id: int            # entity that depends
    downstream: str
    upstream_id: int              # entity it depends on
    upstream: str
    attribute: str                # the dependency attribute, e.g. depends_on_python_version
    watched: str                  # the upstream attribute it watches, e.g. python_version
    scope: str


@dataclass
class IgnoredDependency:
    memory_id: int
    entity: str
    attribute: str
    value: str
    reason: str


@dataclass
class UpstreamChange:
    memory_id: int                # the memory that stopped being current
    new_memory_id: object         # the value that took over (None when the value was ended)
    entity_id: int
    entity: str
    attribute: str
    scope: str
    old_value: str
    new_value: object
    change: str                   # superseded | refined | corrected | ended
    changed_at: str

    def describe(self) -> str:
        scope = "" if self.scope == "general" else f" ({self.scope})"
        what = f"{self.entity}'s {attribute_label(self.attribute)}{scope}"
        verb = CHANGE_WORDS.get(self.change, "changed")
        if self.new_value is None:
            return (f"{what} {verb}: {self.old_value} [M{self.memory_id}] is no longer current "
                    f"(recorded on {self.changed_at[:10]})")
        return (f"{what} {verb} from {self.old_value} [M{self.memory_id}] to {self.new_value} "
                f"[M{self.new_memory_id}] (recorded on {self.changed_at[:10]})")


@dataclass
class Impact:
    memory_id: int                # the downstream memory that may need revalidation
    entity: str
    attribute: str
    value: str
    scope: str
    change: UpstreamChange
    path: list                    # entity names, upstream first: [Server Orion, App Nimbus, App Ledger]
    dependency_ids: list          # the dependency memories followed, in the same order
    last_confirmed: str
    reason: str = ""

    @property
    def hops(self) -> int:
        return len(self.dependency_ids)


@dataclass
class ImpactReport:
    impacts: list = field(default_factory=list)
    edges: list = field(default_factory=list)
    ignored: list = field(default_factory=list)
    changes: list = field(default_factory=list)

    def reasons(self) -> dict:
        """{memory_id: [reasons]}: the `revalidation` argument of confidence.assess_many()."""
        found = defaultdict(list)
        for impact in self.impacts:
            if impact.reason not in found[impact.memory_id]:
                found[impact.memory_id].append(impact.reason)
        return dict(found)


@dataclass
class Confirmation:
    """One stored confirmation of a memory, at or after an upstream change."""
    kind: str                     # evidence | review
    at: str                       # as stored: evidence.added_at or decisions.created_at
    source: object                # source name (evidence); None for a review
    trust: object                 # source trust level (evidence); None for a review
    observation_id: object
    text: str                     # the observation's text (evidence) or the reviewer decision's explanation
    decision: object = None       # e.g. 'COEXIST/human_keep_both' (review)


@dataclass
class Reached:
    """A memory a change reached but does not flag, because it was confirmed at or after the change."""
    memory_id: int
    entity: str
    attribute: str
    value: str
    scope: str
    change: UpstreamChange
    path: list                    # entity names, upstream first, as in Impact
    dependency_ids: list
    basis: str                    # revalidated | recorded_after
    recorded_at: str
    last_confirmed: str           # the value find_impacts() compared with the change
    confirmations: list = field(default_factory=list)    # Confirmation, oldest first (revalidated only)

    @property
    def hops(self) -> int:
        return len(self.dependency_ids)

    @property
    def revalidated_at(self):
        """When it was first confirmed after the change, or None when no such record is found."""
        return self.confirmations[0].at if self.confirmations else None


@dataclass
class Trace(ImpactReport):
    """find_impacts()'s report, plus the memories each change reached but no longer flags."""
    revalidated: list = field(default_factory=list)       # Reached with basis 'revalidated'
    recorded_after: list = field(default_factory=list)    # Reached with basis 'recorded_after'


def _compatible(a: str, b: str) -> bool:
    return a == b or "general" in (a, b)


def dependency_edges(conn) -> tuple:
    """(edges, ignored): one edge per active dependency memory whose upstream is a known entity."""
    entities = {r["key"]: r for r in conn.execute("SELECT id, key, name FROM entities")}
    edges, ignored = [], []
    rows = conn.execute(
        "SELECT m.id, m.entity_id, m.attribute, m.value, m.scope, e.key, e.name FROM memories m "
        "JOIN entities e ON e.id = m.entity_id WHERE m.status = 'active' ORDER BY m.id").fetchall()
    for r in rows:
        if not is_dependency_attribute(r["attribute"]):
            continue
        target_key = entity_key(str(r["value"]).strip(" ."))
        if target_key == r["key"]:
            ignored.append(IgnoredDependency(r["id"], r["name"], r["attribute"], r["value"],
                                             "An entity cannot depend on itself; this record is ignored."))
            continue
        upstream = entities.get(target_key)
        if upstream is None:
            ignored.append(IgnoredDependency(r["id"], r["name"], r["attribute"], r["value"],
                                             f"No memory exists about '{r['value']}', so nothing can change it."))
            continue
        edges.append(DependencyEdge(r["id"], r["entity_id"], r["name"], upstream["id"], upstream["name"],
                                    r["attribute"], upstream_attribute(r["attribute"]), r["scope"]))
    return edges, ignored


def upstream_changes(conn) -> list:
    """Every time a current value stopped being current, oldest first."""
    rows = conn.execute(
        """SELECT h.memory_id, h.change, h.changed_at, m.entity_id, e.name AS entity, m.attribute, m.scope,
                  m.value AS old_value, d.memory_id AS decision_memory_id, d.sub_type, n.value AS decision_value
           FROM memory_history h
           JOIN memories m ON m.id = h.memory_id
           JOIN entities e ON e.id = m.entity_id
           LEFT JOIN decisions d ON d.id = h.decision_id
           LEFT JOIN memories n ON n.id = d.memory_id
           WHERE h.field = 'status' AND h.old_value = 'active' AND h.new_value IN ('historical', 'corrected')
           ORDER BY h.changed_at, h.id""").fetchall()
    changes = []
    for r in rows:
        new_id = r["decision_memory_id"]
        new_value = None
        if new_id is not None and new_id != r["memory_id"] and r["sub_type"] != "human_end":
            new_value = r["decision_value"]          # the value that took over (an ending stores none)
        changes.append(UpstreamChange(r["memory_id"], new_id if new_value is not None else None, r["entity_id"],
                                      r["entity"], r["attribute"], r["scope"], r["old_value"], new_value,
                                      r["change"], r["changed_at"]))
    return changes


def _last_confirmed(conn, memory) -> str:
    """When the memory was last confirmed: recorded, supported again by a source that is not unverified
    (the same rule the support assessment uses), or accepted by a reviewer."""
    times = [memory["recorded_at"]]
    times += [r[0] for r in conn.execute(
        "SELECT ev.added_at FROM evidence ev JOIN sources s ON s.id = ev.source_id "
        "WHERE ev.memory_id = ? AND s.trust_level != 'unverified'", (memory["id"],))]
    times += [r["created_at"] for r in conn.execute(
        "SELECT decision, sub_type, created_at FROM decisions WHERE memory_id = ? AND decided_by = 'human'",
        (memory["id"],)) if (r["decision"], r["sub_type"]) in confidence.CONFIRMING_HUMAN_DECISIONS]
    return max(t for t in times if t)


def _flaggable(conn, entity_id: int) -> list:
    return [r for r in conn.execute(
        "SELECT m.id, m.attribute, m.value, m.scope, m.recorded_at, e.name FROM memories m "
        "JOIN entities e ON e.id = m.entity_id WHERE m.entity_id = ? AND m.status = 'active' ORDER BY m.id",
        (entity_id,)) if not is_dependency_attribute(r["attribute"]) and attribute_kind(r["attribute"]) != "event"]


def _reason(change: UpstreamChange, path: list, dependency_ids: list, attribute: str, last_confirmed: str) -> str:
    watched = attribute_label(change.attribute)
    if len(path) == 2:
        link = f"{path[1]} depends on {path[0]} for its {watched} [M{dependency_ids[0]}]"
    else:
        chain = " → ".join(reversed(path))
        refs = ", ".join(f"M{i}" for i in reversed(dependency_ids))
        link = (f"{path[-1]} depends on {path[0]} for its {watched} through {', '.join(path[1:-1])} "
                f"({chain}; dependencies {refs})")
    return (f"Revalidation: {change.describe()}. {link}. This {attribute_label(attribute)} memory was last "
            f"confirmed on {last_confirmed[:10]}, before that change.")


# A hypothetical change is dated after every stored time. The traversal marks a reached memory only when the change
# is later than the memory's last confirmation, and a change that has not happened yet is later than every
# confirmation in memory, so every memory the change reaches counts.
WHAT_IF_TIME = "9999-12-31T23:59:59"


def reach_if_changed(conn, entity_id: int, attribute: str, scope: str, memory_id: int = None,
                     edges: list = None) -> list:
    """The memories a change of entity_id's `attribute` in `scope` would mark for revalidation: Impact objects
    (memory, path, dependency ids, hops) from the one traversal find_impacts() uses (_traverse), with the same rules:
    the attribute at every hop, environments, shortest path, cycles. `memory_id` is the current value that would
    change, if there is one. The change is never stored; reads only. Impact.reason is left empty: the engine's
    reason text describes a recorded change. Pass `edges` (dependency_edges()[0]) to avoid reading them again."""
    entity = conn.execute("SELECT name FROM entities WHERE id = ?", (entity_id,)).fetchone()
    if edges is None:
        edges, _ = dependency_edges(conn)
    change = UpstreamChange(memory_id, None, entity_id, entity["name"] if entity else "", attribute, scope, "", None,
                            "changed", WHAT_IF_TIME)
    report = ImpactReport(edges=list(edges), changes=[change])
    _traverse(conn, report)
    for impact in report.impacts:
        impact.reason = ""
    return report.impacts


def find_impacts(conn) -> ImpactReport:
    """Every memory that may need revalidation now, with the change and the path that reach it. Reads only."""
    edges, ignored = dependency_edges(conn)
    report = ImpactReport(edges=edges, ignored=ignored, changes=upstream_changes(conn))
    _traverse(conn, report)
    return report


def trace(conn) -> Trace:
    """find_impacts(), plus every memory a change reached that was confirmed at or after it. Reads only."""
    edges, ignored = dependency_edges(conn)
    result = Trace(edges=edges, ignored=ignored, changes=upstream_changes(conn))

    def reached(memory, change, path, dependency_ids, last_confirmed):
        recorded_after = change.changed_at <= memory["recorded_at"]
        item = Reached(memory["id"], memory["name"], memory["attribute"], memory["value"], memory["scope"],
                       change, path, dependency_ids, "recorded_after" if recorded_after else "revalidated",
                       memory["recorded_at"], last_confirmed,
                       [] if recorded_after else _confirmations(conn, memory["id"], change.changed_at))
        (result.recorded_after if recorded_after else result.revalidated).append(item)

    _traverse(conn, result, reached)
    return result


def _confirmations(conn, memory_id: int, since: str) -> list:
    """The stored confirmations of a memory at or after `since`, oldest first: the same records
    _last_confirmed() counts (evidence from a source that is not unverified, confirming reviewer decisions)."""
    found = [Confirmation("evidence", r["added_at"], r["source"], r["trust_level"], r["observation_id"], r["text"])
             for r in conn.execute(
                 "SELECT ev.added_at, ev.observation_id, s.name AS source, s.trust_level, o.text FROM evidence ev "
                 "JOIN sources s ON s.id = ev.source_id JOIN observations o ON o.id = ev.observation_id "
                 "WHERE ev.memory_id = ? AND s.trust_level != 'unverified' AND ev.added_at >= ? "
                 "ORDER BY ev.added_at, ev.id", (memory_id, since))]
    found += [Confirmation("review", r["created_at"], None, None, r["observation_id"], r["explanation"],
                           f"{r['decision']}/{r['sub_type']}")
              for r in conn.execute(
                  "SELECT decision, sub_type, created_at, explanation, observation_id FROM decisions "
                  "WHERE memory_id = ? AND decided_by = 'human' AND created_at >= ? ORDER BY created_at, id",
                  (memory_id, since))
              if (r["decision"], r["sub_type"]) in confidence.CONFIRMING_HUMAN_DECISIONS]
    return sorted(found, key=lambda c: c.at)


def _traverse(conn, report: ImpactReport, on_confirmed=None) -> None:
    """The one traversal behind find_impacts() and trace(): fills report.impacts. A memory reached by a change
    but confirmed at or after it is skipped, and passed to on_confirmed when one is given."""
    by_upstream = defaultdict(list)
    for edge in report.edges:
        by_upstream[edge.upstream_id].append(edge)
    confirmed, flaggable = {}, {}                       # each looked up once per memory / entity

    for change in report.changes:
        visited = {change.entity_id}                    # the changed entity is never flagged by its own change
        queue = deque([(change.entity_id, change.scope, [change.entity], [])])
        while queue:
            upstream_id, scope, path, dependency_ids = queue.popleft()
            for edge in by_upstream.get(upstream_id, []):
                if edge.watched != change.attribute or not _compatible(edge.scope, scope):
                    continue
                if edge.downstream_id in visited:        # a cycle, or already reached by a shorter path
                    continue
                visited.add(edge.downstream_id)
                reach = edge.scope if edge.scope != "general" else scope
                hop_path, hop_ids = path + [edge.downstream], dependency_ids + [edge.memory_id]
                if edge.downstream_id not in flaggable:
                    flaggable[edge.downstream_id] = _flaggable(conn, edge.downstream_id)
                for m in flaggable[edge.downstream_id]:
                    if not _compatible(m["scope"], reach):
                        continue
                    if m["id"] not in confirmed:
                        confirmed[m["id"]] = _last_confirmed(conn, m)
                    if change.changed_at <= confirmed[m["id"]]:
                        if on_confirmed is not None:
                            on_confirmed(m, change, hop_path, hop_ids, confirmed[m["id"]])
                        continue                         # confirmed again after the change
                    report.impacts.append(Impact(
                        m["id"], m["name"], m["attribute"], m["value"], m["scope"], change, hop_path, hop_ids,
                        confirmed[m["id"]],
                        _reason(change, hop_path, hop_ids, m["attribute"], confirmed[m["id"]])))
                queue.append((edge.downstream_id, reach, hop_path, hop_ids))


@dataclass
class ChangeOutcome:
    """What one upstream change did, from a trace."""
    change: UpstreamChange
    watched_by: list              # DependencyEdges that watch it directly (subject, attribute, environment)
    impacts: list                 # Impact: memories it flags now
    revalidated: list             # Reached: memories it reached that were confirmed again since
    recorded_after: list          # Reached: memories it reached that were only recorded after it

    @property
    def category(self) -> str:
        """affecting: flags memories now. revalidated: flags none, and reached memories confirmed again since.
        no_impact: watched, but flags nothing and nothing was revalidated. unwatched: no link watches it."""
        if self.impacts:
            return "affecting"
        if self.revalidated:
            return "revalidated"
        return "no_impact" if self.watched_by else "unwatched"


def watches(edge: DependencyEdge, change: UpstreamChange) -> bool:
    """True if the link relies directly on the value that changed: the same rule the traversal starts from."""
    return (edge.upstream_id == change.entity_id and edge.watched == change.attribute
            and _compatible(edge.scope, change.scope))


def change_outcomes(result: Trace) -> list:
    """One ChangeOutcome per upstream change in the trace, newest first."""
    outcomes = [ChangeOutcome(change, [e for e in result.edges if watches(e, change)],
                              [i for i in result.impacts if i.change is change],
                              [r for r in result.revalidated if r.change is change],
                              [r for r in result.recorded_after if r.change is change])
                for change in result.changes]
    return sorted(outcomes, key=lambda o: (o.change.changed_at, o.change.memory_id), reverse=True)


def revalidation_reasons(conn) -> dict:
    """{memory_id: [reasons]}, ready for confidence.assess(conn, id, revalidation=...) or assess_many()."""
    return find_impacts(conn).reasons()


def assess_memories(conn, memory_ids, reasons: dict = None) -> dict:
    """Support assessments (confidence.assess_many) with dependency revalidation included.

    Detection runs once for the whole call. A caller that already has `reasons` (from
    revalidation_reasons) passes them, so one page render never runs detection twice. The support rules
    themselves are unchanged: revalidation is the existing 'needs attention' input of the confidence engine.
    """
    if reasons is None:
        reasons = revalidation_reasons(conn)
    return confidence.assess_many(conn, memory_ids, revalidation=reasons)


def assess_memory(conn, memory_id: int, reasons: dict = None):
    """One memory's assessment with dependency revalidation included, or None if it does not exist."""
    return assess_memories(conn, [memory_id], reasons).get(memory_id)
