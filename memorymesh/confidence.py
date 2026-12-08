"""How well a memory is supported, explained from the stored records only.

This is NOT a probability and it is not calibrated. MemoryMesh does not compute a confidence number,
and the AI is never asked for one. Instead, each part of the evidence is reported on its own, and one
of three labels is chosen by fixed rules that are written out below and repeated in every assessment:

  How it was read     the extraction method of the original note, and whether the start date was
                      written in the text or estimated from the day the note was received
  Source reliability  the trust level of each source, as set by the user ('verified', 'normal',
                      'unverified'); MemoryMesh does not rate sources itself
  Evidence            how many DISTINCT sources support the memory (the same source repeating itself
                      counts once)
  Human verification  whether a reviewer accepted this memory or decided it is true alongside another;
                      a reviewer rejecting or ending something never counts as support
  Open problems       claims waiting for review that refer to this memory, each named by kind
                      (contradiction, negation, uncertain claim, other review), and revalidation
                      reasons passed in by the caller (dependency changes, added in a later phase)

Labels (only for active memories; every other status already says what MemoryMesh believes):
  needs_attention  any open problem, whatever the support
  well_supported   confirmed by a reviewer, or at least two distinct sources that are not
                   'unverified', at least one of them 'verified'
  supported        everything else that is active

Nothing here writes to the database or influences a decision: the decision engine never reads it.

Known limitation: a source keeps the trust level it was given when MemoryMesh first saw it. A later
note that names the same source with another trust level does not change it, so the assessment uses
the first level.
"""
from dataclasses import dataclass, field
from typing import Optional, Sequence

from . import db
from .normalize import value_key

WELL_SUPPORTED, SUPPORTED, NEEDS_ATTENTION = "well_supported", "supported", "needs_attention"
LABELS = {
    WELL_SUPPORTED: "Well supported",
    SUPPORTED: "Supported",
    NEEDS_ATTENTION: "Needs attention",
}
RULES = (
    "Needs attention: a claim waiting for review refers to this memory, or it needs revalidation.",
    "Well supported: confirmed by a reviewer, or at least two distinct sources that are not unverified, "
    "at least one of them verified.",
    "Supported: any other current memory.",
)
DISCLAIMER = ("A rule-based summary of the stored evidence, not a probability. Source trust levels are set "
              "by the user.")

# The only human decisions that count as confirming a memory: a reviewer accepted it, or decided it is
# true alongside another value. Listed explicitly so that a rejection (REJECT/human_reject) or an ending
# (MODIFY/human_end) can never count as support, whichever memory the decision row points at.
CONFIRMING_HUMAN_DECISIONS = {("REPLACE", "human_accept"), ("COEXIST", "human_accept"),
                              ("COEXIST", "human_keep_both")}

# Kinds of open problem, each shown with its own prefix so the reasons say exactly what is wrong
CONTRADICTION, NEGATION, UNCERTAIN, OTHER_REVIEW, REVALIDATION = (
    "contradiction", "negation", "uncertain", "review", "revalidation")
PROBLEM_KINDS = {
    CONTRADICTION: "Contradiction",
    NEGATION: "Negation",
    UNCERTAIN: "Uncertain claim",
    OTHER_REVIEW: "Open review",
    REVALIDATION: "Revalidation",
}

EXTRACTION_BASIS = {
    "rules": "Read by the built-in rules (no AI)",
    "llm": "Proposed by AI extraction, then checked by MemoryMesh's rules",
    "demo": "Saved demo claims, checked by MemoryMesh's rules",
    "structured": "Entered as a structured claim (no AI), checked by MemoryMesh's rules",
}


@dataclass
class SupportingSource:
    name: str
    trust: str
    observations: int                     # how many of this source's notes support the memory
    first_seen: str                       # when this source first supported it


@dataclass
class OpenReview:
    memory_id: int                        # the claim waiting for review
    value: str
    sub_type: str                         # why it was sent to review (conflict, negated, uncertain, ...)
    kind: str                             # contradiction | negation | uncertain | review
    reason: str                           # plain-English reason, starting with the kind


@dataclass
class Assessment:
    memory_id: int
    status: str
    label: Optional[str]                  # one of LABELS, or None when the memory is not active
    reasons: list                         # why this label, in plain English
    extraction_method: Optional[str]      # rules | llm | demo | structured
    extraction_basis: str                 # the method in words
    date_estimated: bool                  # True: the start date was not written in the text
    original_source: str
    original_trust: str
    sources: list = field(default_factory=list)          # SupportingSource, one per DISTINCT source
    supporting_observations: int = 0                     # every supporting note, repeats included
    human_confirmations: list = field(default_factory=list)   # confirming reviewer decisions (dicts)
    open_reviews: list = field(default_factory=list)          # OpenReview
    revalidation: list = field(default_factory=list)          # reasons passed in by the caller

    @property
    def label_text(self) -> str:
        return LABELS.get(self.label, "No label (not a current memory)")

    @property
    def distinct_sources(self) -> int:
        return len(self.sources)

    @property
    def verified_sources(self) -> int:
        return sum(1 for s in self.sources if s.trust == "verified")

    @property
    def unverified_sources(self) -> int:
        return sum(1 for s in self.sources if s.trust == "unverified")

    @property
    def human_confirmed(self) -> bool:
        return bool(self.human_confirmations)


def _sources(conn, memory) -> tuple:
    """Distinct supporting sources (the original one included) and the number of supporting notes."""
    rows = conn.execute(
        """SELECT s.name, s.trust_level, COUNT(DISTINCT ev.observation_id) AS observations,
                  MIN(ev.added_at) AS first_seen
           FROM evidence ev JOIN sources s ON s.id = ev.source_id
           WHERE ev.memory_id = ? GROUP BY s.id ORDER BY first_seen, s.id""", (memory["id"],)).fetchall()
    sources = [SupportingSource(r["name"], r["trust_level"], r["observations"], r["first_seen"]) for r in rows]
    if memory["source_name"] not in {s.name for s in sources}:      # every memory row has an evidence row
        sources.insert(0, SupportingSource(memory["source_name"], memory["source_trust"], 1, memory["recorded_at"]))
    observations = conn.execute("SELECT COUNT(DISTINCT observation_id) FROM evidence WHERE memory_id = ?",
                                (memory["id"],)).fetchone()[0]
    return sources, max(observations, 1)


def _human_confirmations(conn, memory_id: int) -> list:
    rows = conn.execute(
        "SELECT id, decision, sub_type, explanation, created_at FROM decisions "
        "WHERE memory_id = ? AND decided_by = 'human' ORDER BY id", (memory_id,)).fetchall()
    return [dict(r) for r in rows if (r["decision"], r["sub_type"]) in CONFIRMING_HUMAN_DECISIONS]


def _open_reviews(conn, memory) -> list:
    """Claims still waiting for review whose review decision names this memory."""
    rows = conn.execute(
        """SELECT p.id, p.value, d.sub_type FROM memories p
           JOIN decisions d ON d.memory_id = p.id AND d.decision = 'REVIEW'
           WHERE p.status = 'pending_review' AND d.related_memory_id = ? AND p.id != ?
           ORDER BY p.id""", (memory["id"], memory["id"])).fetchall()
    found, seen = [], set()
    for r in rows:
        if r["id"] in seen:
            continue
        seen.add(r["id"])
        different = value_key(memory["attribute"], r["value"]) != value_key(memory["attribute"], memory["value"])
        if r["sub_type"] == "negated":
            kind, text = NEGATION, f"M{r['id']} says '{r['value']}' is no longer true"
        elif r["sub_type"] == "uncertain":
            kind, text = UNCERTAIN, f"M{r['id']} suggests '{r['value']}', but the writer was not sure"
        elif r["sub_type"] == "conflict" or different:
            kind, text = CONTRADICTION, f"M{r['id']} gives a different value ({r['value']})"
        else:
            kind, text = OTHER_REVIEW, (f"M{r['id']} refers to this memory "
                                        f"({r['sub_type'].replace('_', ' ')})")
        found.append(OpenReview(r["id"], r["value"], r["sub_type"], kind,
                                f"{PROBLEM_KINDS[kind]}: {text}. It is waiting for review."))
    return found


def _revalidation_reason(reason) -> str:
    text = str(reason).strip()
    prefix = f"{PROBLEM_KINDS[REVALIDATION]}: "
    return text if text.startswith(prefix) else prefix + text


def _plural(n: int, word: str) -> str:
    return f"{n} {word}" + ("" if n == 1 else "s")


def assess(conn, memory_id: int, revalidation: Sequence[str] = ()) -> Optional[Assessment]:
    """The support assessment of one memory, or None if it does not exist. Reads only."""
    memory = db.get_memory(conn, memory_id)
    if memory is None:
        return None
    observation = conn.execute("SELECT extraction_method FROM observations WHERE id = ?",
                               (memory["observation_id"],)).fetchone()
    method = observation["extraction_method"] if observation else None
    sources, observations = _sources(conn, memory)
    a = Assessment(
        memory_id=memory["id"], status=memory["status"], label=None, reasons=[],
        extraction_method=method, extraction_basis=EXTRACTION_BASIS.get(method, "Unknown extraction method"),
        date_estimated=bool(memory["valid_from_approx"]), original_source=memory["source_name"],
        original_trust=memory["source_trust"], sources=sources, supporting_observations=observations,
        human_confirmations=_human_confirmations(conn, memory["id"]),
        open_reviews=_open_reviews(conn, memory) if memory["status"] == "active" else [],
        revalidation=[_revalidation_reason(r) for r in revalidation if str(r).strip()]
        if memory["status"] == "active" else [])

    if memory["status"] != "active":
        a.reasons = [f"Only current memories get a support label; this one is {memory['status'].replace('_', ' ')}."]
        return a

    counted = [s for s in sources if s.trust != "unverified"]
    verified = [s for s in counted if s.trust == "verified"]
    support = (f"Supported by {_plural(len(sources), 'distinct source')} ({len(verified)} verified"
               + (f", {_plural(a.unverified_sources, 'unverified source')} not counted towards support"
                  if a.unverified_sources else "")
               + f") across {_plural(observations, 'note')}.")

    if a.open_reviews or a.revalidation:
        a.label = NEEDS_ATTENTION
        a.reasons = [r.reason for r in a.open_reviews] + list(a.revalidation) + [support]
    elif a.human_confirmed:
        a.label = WELL_SUPPORTED
        a.reasons = [f"Confirmed by a reviewer ({a.human_confirmations[-1]['created_at'][:10]}).", support]
    elif len(counted) >= 2 and verified:
        a.label = WELL_SUPPORTED
        a.reasons = [support]
    else:
        a.label = SUPPORTED
        missing = ("only one source that is not unverified" if len(counted) < 2
                   else "no verified source among them")
        a.reasons = [support, f"Not 'well supported': {missing}, and no reviewer has confirmed it."]
    return a


def assess_many(conn, memory_ids, revalidation: dict = None) -> dict:
    """{memory_id: Assessment} for several memories; `revalidation` maps a memory id to its reasons."""
    revalidation = revalidation or {}
    found = {}
    for memory_id in memory_ids:
        assessment = assess(conn, memory_id, revalidation.get(memory_id, ()))
        if assessment is not None:
            found[memory_id] = assessment
    return found
