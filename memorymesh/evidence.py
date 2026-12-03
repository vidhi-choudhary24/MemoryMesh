"""Provenance of one memory, gathered from the stored records only.

Nothing here is estimated or scored: every field is a column MemoryMesh already stores. There is no
confidence value, because MemoryMesh does not compute one; trust is the level of each source, set by
the user when the source is first seen.
"""
from dataclasses import dataclass, field
from typing import Optional

from . import db


@dataclass
class Evidence:
    memory: dict                         # the memory row (with entity, source, original text)
    extraction_method: Optional[str]     # llm, rules or demo: how the original text was turned into facts
    received_at: Optional[str]           # when MemoryMesh received the original text
    supporting: list = field(default_factory=list)   # every observation that supports the memory
    decisions: list = field(default_factory=list)    # decisions that created, changed or compared with it
    history: list = field(default_factory=list)      # field-level change log


def evidence_for(conn, memory_id: int) -> Optional[Evidence]:
    m = db.get_memory(conn, memory_id)
    if m is None:
        return None
    obs = conn.execute("SELECT observed_at, extraction_method FROM observations WHERE id = ?",
                       (m["observation_id"],)).fetchone()
    supporting = [dict(r) for r in conn.execute(
        """SELECT s.name AS source_name, s.trust_level AS source_trust, o.text, o.observed_at,
                  o.extraction_method, ev.added_at
           FROM evidence ev JOIN sources s ON s.id = ev.source_id JOIN observations o ON o.id = ev.observation_id
           WHERE ev.memory_id = ? ORDER BY ev.added_at, ev.id""", (memory_id,))]
    decisions = [dict(r) for r in conn.execute(
        "SELECT * FROM decisions WHERE memory_id = ? OR related_memory_id = ? ORDER BY id", (memory_id, memory_id))]
    history = [dict(r) for r in conn.execute(
        "SELECT changed_at, change, field, old_value, new_value FROM memory_history WHERE memory_id = ? "
        "ORDER BY changed_at, id", (memory_id,))]
    return Evidence(dict(m), obs["extraction_method"] if obs else None, obs["observed_at"] if obs else None,
                    supporting, decisions, history)
