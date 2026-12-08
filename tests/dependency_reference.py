"""A frozen copy of dependency_impact.find_impacts() as it was before Stage 4C (HEAD 861f0bc plus Stage 4A/4B,
which did not touch it), used only by tests to prove the shared traversal changed nothing.

Not a test module (no test_ prefix): imported by test_dependency_impact.py and test_dependency_trace.py.
"""
from collections import defaultdict, deque

from memorymesh.dependency_impact import (Impact, ImpactReport, _compatible, _flaggable, _last_confirmed, _reason,
                                          dependency_edges, find_impacts, trace, upstream_changes)


def reference_find_impacts(conn) -> ImpactReport:
    """Every memory that may need revalidation now, with the change and the path that reach it. Reads only."""
    edges, ignored = dependency_edges(conn)
    by_upstream = defaultdict(list)
    for edge in edges:
        by_upstream[edge.upstream_id].append(edge)
    report = ImpactReport(edges=edges, ignored=ignored, changes=upstream_changes(conn))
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
                        continue                         # confirmed again after the change
                    report.impacts.append(Impact(
                        m["id"], m["name"], m["attribute"], m["value"], m["scope"], change, hop_path, hop_ids,
                        confirmed[m["id"]],
                        _reason(change, hop_path, hop_ids, m["attribute"], confirmed[m["id"]])))
                queue.append((edge.downstream_id, reach, hop_path, hop_ids))
    return report


def snapshot(report) -> list:
    """Every field of every impact, in order, as plain values."""
    return [(i.memory_id, i.entity, i.attribute, i.value, i.scope, i.change.memory_id, i.change.new_memory_id,
             i.change.change, i.change.changed_at, list(i.path), list(i.dependency_ids), i.hops, i.last_confirmed,
             i.reason) for i in report.impacts]


def assert_equivalent(conn) -> None:
    """The frozen detection, the new find_impacts() and trace() agree exactly on this database."""
    reference, current, traced = reference_find_impacts(conn), find_impacts(conn), trace(conn)
    assert type(current) is ImpactReport
    for name in ("edges", "ignored", "changes", "impacts"):
        assert getattr(current, name) == getattr(reference, name) == getattr(traced, name), name
    assert snapshot(current) == snapshot(reference) == snapshot(traced)
    assert current.reasons() == reference.reasons() == traced.reasons()
    for item in traced.revalidated + traced.recorded_after:     # reached, never also flagged by that change
        assert item.change.changed_at <= item.last_confirmed
        assert not any(i.memory_id == item.memory_id and i.change is item.change for i in traced.impacts)
