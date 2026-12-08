"""The Dependency overview, worked out from what is stored. Reads only.

    s = summary(conn)

gives the numbers and lists the Dependency intelligence home page shows. Everything comes from one
dependency_impact.find_impacts() report plus one count of active memories, so the dashboard uses exactly
the rules that flag memories everywhere else (graph, support labels, Ask): nothing is re-implemented.

    * Dependency links: active dependency memories whose upstream is a known subject (the report's
      edges). Links that are ignored (a subject depending on itself, or an upstream nothing is known
      about) are counted separately, with the reason, and never as links.
    * Upstream subjects: subjects that at least one link relies on. Downstream subjects: subjects that
      rely on at least one other. A subject in the middle of a chain is both.
    * Needs revalidation: distinct memories with at least one revalidation reason now.
    * Relevant upstream changes: changes that at least one current link watches: the same subject, the
      attribute the link watches, and a compatible environment (equal, or either is 'general'), the
      same rule find_impacts() follows. Other changes (a subject nobody depends on, an attribute no link
      watches, another environment) are not relevant to dependencies and are left out.
    * Affected memories, grouped by the subject they belong to, with every reason and the shortest
      number of hops from a change.

Only counts that can be worked out exactly are given; whether a number should be shown (for example,
'nothing needs revalidation' means little when there are no links) is the page's decision.
"""
from collections import defaultdict
from dataclasses import dataclass, field

from . import dependency_impact
from .dependency_impact import ImpactReport, UpstreamChange, _compatible


@dataclass
class RelevantChange:
    change: UpstreamChange
    watched_by: list                  # the DependencyEdges that watch it, in memory-id order
    flagged: list                     # ids of memories flagged now because of it, ascending

    @property
    def dependents(self) -> list:
        """The subjects that rely directly on the value that changed, in name order."""
        return sorted({edge.downstream for edge in self.watched_by})


@dataclass
class AffectedMemory:
    memory_id: int
    attribute: str
    value: str
    scope: str
    hops: int                         # the fewest links between it and any change that flags it
    reasons: list                     # every revalidation reason, in the order the engine found them
    changes: list                     # the UpstreamChanges that flag it, without repeats


@dataclass
class AffectedSubject:
    entity: str
    memories: list                    # AffectedMemory, ascending memory id

    @property
    def hops(self) -> int:
        return min(m.hops for m in self.memories)


@dataclass
class Summary:
    active_memories: int              # every active memory, dependency links included
    dependency_links: int             # active links with a known upstream (the report's edges)
    upstream_subjects: list           # names, sorted
    downstream_subjects: list         # names, sorted
    needs_revalidation: int           # distinct memories
    ignored: list                     # dependency_impact.IgnoredDependency
    changes: list                     # RelevantChange, newest first
    affected: list                    # AffectedSubject
    report: ImpactReport = field(repr=False, default=None)

    @property
    def is_empty(self) -> bool:
        return self.active_memories == 0

    @property
    def has_links(self) -> bool:
        return self.dependency_links > 0


def _watches(edge, change: UpstreamChange) -> bool:
    return (edge.upstream_id == change.entity_id and edge.watched == change.attribute
            and _compatible(edge.scope, change.scope))


def relevant_changes(report: ImpactReport) -> list:
    """The report's changes that at least one link watches, newest first, each with the links that watch
    it and the memories it flags now."""
    flagged = defaultdict(set)
    for impact in report.impacts:
        flagged[id(impact.change)].add(impact.memory_id)
    found = []
    for change in report.changes:
        watching = [edge for edge in report.edges if _watches(edge, change)]
        if watching:
            found.append(RelevantChange(change, watching, sorted(flagged[id(change)])))
    found.sort(key=lambda c: (c.change.changed_at, c.change.memory_id), reverse=True)
    return found


def affected_by_subject(report: ImpactReport) -> list:
    """Flagged memories grouped by subject: the closest subjects first (fewest hops), then by name."""
    memories = {}
    for impact in report.impacts:
        m = memories.get(impact.memory_id)
        if m is None:
            m = memories[impact.memory_id] = (impact.entity, AffectedMemory(
                impact.memory_id, impact.attribute, impact.value, impact.scope, impact.hops, [], []))
        memory = m[1]
        memory.hops = min(memory.hops, impact.hops)
        if impact.reason not in memory.reasons:
            memory.reasons.append(impact.reason)
        if not any(c is impact.change for c in memory.changes):
            memory.changes.append(impact.change)
    by_subject = defaultdict(list)
    for entity, memory in memories.values():
        by_subject[entity].append(memory)
    subjects = [AffectedSubject(entity, sorted(items, key=lambda m: m.memory_id))
                for entity, items in by_subject.items()]
    return sorted(subjects, key=lambda s: (s.hops, s.entity))


def summary(conn, report: ImpactReport = None) -> Summary:
    """Everything the Dependency overview shows. Pass a report already worked out for this page render to
    avoid running detection twice. Reads only."""
    if report is None:
        report = dependency_impact.find_impacts(conn)
    active = conn.execute("SELECT COUNT(*) FROM memories WHERE status = 'active'").fetchone()[0]
    return Summary(
        active_memories=active,
        dependency_links=len(report.edges),
        upstream_subjects=sorted({edge.upstream for edge in report.edges}),
        downstream_subjects=sorted({edge.downstream for edge in report.edges}),
        needs_revalidation=len(report.reasons()),
        ignored=list(report.ignored),
        changes=relevant_changes(report),
        affected=affected_by_subject(report),
        report=report)
