"""Support assessment (memorymesh/confidence.py): explained labels from stored records only.

In-memory databases only; rules extraction (no AI). Each test builds the history it needs.
"""
import pytest

from memorymesh import confidence, db, demo
from memorymesh.confidence import NEEDS_ATTENTION, SUPPORTED, WELL_SUPPORTED, assess, assess_many
from memorymesh.evidence import evidence_for
from memorymesh.memory import ingest, resolve_review
from memorymesh.preview import state_token

PY = "Server Orion uses Python 3.11 in production."


@pytest.fixture
def conn():
    c = db.connect(":memory:")
    yield c
    c.close()


def add(conn, text, source, trust, day):
    report = ingest(conn, text, source, trust, f"2026-01-{day:02d}", mode="rules")
    assert report.error is None, report.error
    return report.outcomes[0]


def outcome_kind(o):
    return o.decision.decision, o.decision.sub_type


# ---------------- distinct sources ----------------

def test_one_normal_source_is_supported_with_reasons(conn):
    m = add(conn, PY, "Team Chat", "normal", 1).memory_id
    a = assess(conn, m)
    assert a.label == SUPPORTED and a.label_text == "Supported"
    assert a.distinct_sources == 1 and a.verified_sources == 0 and a.supporting_observations == 1
    assert a.reasons[0] == "Supported by 1 distinct source (0 verified) across 1 note."
    assert "only one source that is not unverified" in a.reasons[1]


def test_the_same_source_repeating_itself_counts_once(conn):
    m = add(conn, PY, "Ops Wiki", "verified", 1).memory_id
    for day in (2, 3, 4):
        o = add(conn, PY, "Ops Wiki", "verified", day)
        assert outcome_kind(o) == ("MODIFY", "reinforce") and o.memory_id == m
    a = assess(conn, m)
    assert a.distinct_sources == 1 and a.supporting_observations == 4
    assert [(s.name, s.observations) for s in a.sources] == [("Ops Wiki", 4)]
    assert a.label == SUPPORTED, "four notes from one source are not independent support"


def test_two_distinct_sources_with_one_verified_are_well_supported(conn):
    m = add(conn, PY, "Ops Wiki", "verified", 1).memory_id
    add(conn, PY, "Team Chat", "normal", 2)
    a = assess(conn, m)
    assert a.label == WELL_SUPPORTED
    assert [(s.name, s.trust) for s in a.sources] == [("Ops Wiki", "verified"), ("Team Chat", "normal")]
    assert a.reasons == ["Supported by 2 distinct sources (1 verified) across 2 notes."]


def test_two_normal_sources_without_a_verified_one_are_only_supported(conn):
    m = add(conn, PY, "Team Chat", "normal", 1).memory_id
    add(conn, PY, "SRE Lead", "normal", 2)
    a = assess(conn, m)
    assert a.label == SUPPORTED and a.distinct_sources == 2
    assert "no verified source among them" in a.reasons[1]


def test_two_verified_sources_are_well_supported(conn):
    m = add(conn, PY, "Ops Wiki", "verified", 1).memory_id
    add(conn, PY, "Config Scanner", "verified", 2)
    assert assess(conn, m).label == WELL_SUPPORTED


def test_an_unverified_source_is_listed_but_not_counted_towards_support(conn):
    m = add(conn, PY, "Ops Wiki", "verified", 1).memory_id
    o = add(conn, PY, "Random Blog", "unverified", 2)
    assert outcome_kind(o) == ("MODIFY", "reinforce")
    a = assess(conn, m)
    assert a.distinct_sources == 2 and a.unverified_sources == 1
    assert a.label == SUPPORTED, "a verified source plus an unverified one is not two independent sources"
    assert "1 unverified source not counted towards support" in a.reasons[0]


def test_a_source_keeps_the_trust_level_it_was_first_given(conn):
    # MemoryMesh fixes a source's trust when it is first seen; a later note cannot upgrade it
    m = add(conn, PY, "Team Chat", "normal", 1).memory_id
    add(conn, PY, "Team Chat", "verified", 2)
    a = assess(conn, m)
    assert [(s.name, s.trust) for s in a.sources] == [("Team Chat", "normal")]
    assert a.label == SUPPORTED


# ---------------- human decisions ----------------

DB1 = "Service Rigel's database host is db-rigel-01."
DB2 = "Service Rigel's database host is db-rigel-02."


def conflict(conn):
    """M(current) from a normal source and a conflicting claim waiting for review."""
    current = add(conn, DB1, "Network Wiki", "normal", 1).memory_id
    o = add(conn, DB2, "Team Chat", "normal", 2)
    assert outcome_kind(o) == ("REVIEW", "conflict")
    return current, o.memory_id


def test_an_open_conflict_needs_attention_even_when_well_supported(conn):
    m = add(conn, DB1, "Ops Wiki", "verified", 1).memory_id
    add(conn, DB1, "Config Scanner", "verified", 2)
    assert assess(conn, m).label == WELL_SUPPORTED
    pending = add(conn, DB2, "Team Chat", "normal", 3).memory_id
    a = assess(conn, m)
    assert a.label == NEEDS_ATTENTION
    assert [r.memory_id for r in a.open_reviews] == [pending]
    assert a.reasons[0] == (f"Contradiction: M{pending} gives a different value (db-rigel-02). "
                            "It is waiting for review.")
    assert [r.kind for r in a.open_reviews] == ["contradiction"]
    assert a.reasons[-1].startswith("Supported by 2 distinct sources (2 verified)")


def test_accepting_a_claim_counts_as_human_confirmation(conn):
    old, pending = conflict(conn)
    assert assess(conn, pending).label is None                       # waiting for review: no label
    resolve_review(conn, pending, "accept_new", "Checked on the host.")
    a = assess(conn, pending)
    assert a.status == "active" and a.label == WELL_SUPPORTED and a.human_confirmed
    assert a.human_confirmations[0]["sub_type"] == "human_accept"
    assert a.reasons[0].startswith("Confirmed by a reviewer (")
    assert assess(conn, old).label is None                           # the replaced value is historical


def test_keeping_both_counts_as_human_confirmation_of_the_kept_claim_only(conn):
    current, pending = conflict(conn)
    resolve_review(conn, pending, "keep_both")
    assert assess(conn, pending).label == WELL_SUPPORTED
    a = assess(conn, current)
    assert not a.human_confirmed and a.label == SUPPORTED, "the decision was about the other memory"


def test_a_human_rejection_never_increases_support(conn):
    current, pending = conflict(conn)
    before = assess(conn, current)
    assert before.label == NEEDS_ATTENTION                          # the open conflict
    decision = resolve_review(conn, pending, "keep_existing", "Still db-rigel-01.")
    assert (decision.decision, decision.sub_type) == ("REJECT", "human_reject")
    # The reviewer kept the current value, but a rejection is not counted as confirming it
    after = assess(conn, current)
    assert after.label == SUPPORTED and not after.human_confirmed
    assert (after.distinct_sources, after.supporting_observations) == (before.distinct_sources,
                                                                        before.supporting_observations)
    rejected = assess(conn, pending)
    assert rejected.status == "rejected" and rejected.label is None and not rejected.human_confirmed


def test_ending_a_value_is_not_support(conn):
    current = add(conn, "Server Cetus uses Node.js 20 in production.", "Ops Wiki", "verified", 1).memory_id
    negated = add(conn, "Server Cetus is not running Node.js 20 in production anymore.", "SRE Lead",
                  "normal", 2)
    assert outcome_kind(negated) == ("REVIEW", "negated")
    a = assess(conn, current)
    assert a.label == NEEDS_ATTENTION
    assert a.reasons[0] == (f"Negation: M{negated.memory_id} says '20' is no longer true. "
                            "It is waiting for review.")
    decision = resolve_review(conn, negated.memory_id, "end_current")
    assert (decision.decision, decision.sub_type) == ("MODIFY", "human_end")
    assert assess(conn, current).label is None                       # now historical
    assert not assess(conn, current).human_confirmed and not assess(conn, negated.memory_id).human_confirmed


@pytest.mark.parametrize("decision, sub_type", [("REJECT", "human_reject"), ("MODIFY", "human_end"),
                                                ("REVIEW", "conflict"), ("MODIFY", "reinforce")])
def test_only_accepting_human_decisions_count(conn, decision, sub_type):
    # A human decision row of any other kind pointing at an active memory adds no support
    m = add(conn, PY, "Team Chat", "normal", 1).memory_id
    with conn:
        conn.execute("INSERT INTO decisions (observation_id, memory_id, related_memory_id, decision, sub_type, "
                     "explanation, decided_by, created_at) VALUES (1, ?, NULL, ?, ?, 'test', 'human', "
                     "'2026-01-05T09:00:00')", (m, decision, sub_type))
    a = assess(conn, m)
    assert a.label == SUPPORTED and not a.human_confirmed


def test_a_rules_decision_named_like_a_human_one_does_not_count(conn):
    m = add(conn, PY, "Team Chat", "normal", 1).memory_id
    with conn:
        conn.execute("INSERT INTO decisions (observation_id, memory_id, related_memory_id, decision, sub_type, "
                     "explanation, decided_by, created_at) VALUES (1, ?, NULL, 'COEXIST', 'human_accept', "
                     "'test', 'rules', '2026-01-05T09:00:00')", (m,))
    assert not assess(conn, m).human_confirmed


def test_accepting_an_unverified_new_claim_is_human_confirmation(conn):
    o = add(conn, "Server Mensa uses Python 3.9 in production.", "Random Blog", "unverified", 1)
    assert outcome_kind(o) == ("REVIEW", "unverified_new")
    resolve_review(conn, o.memory_id, "accept_new")
    a = assess(conn, o.memory_id)
    assert a.label == WELL_SUPPORTED and a.human_confirmed and a.unverified_sources == 1


# ---------------- open problems and revalidation ----------------

def test_an_uncertain_claim_waiting_for_review_with_the_same_value_still_needs_attention(conn):
    m = add(conn, "Server Cetus uses Node.js 20 in production.", "Ops Wiki", "verified", 1).memory_id
    o = add(conn, "I think Server Cetus might be on Node.js 22 in production.", "Team Chat", "normal", 2)
    assert outcome_kind(o) == ("REVIEW", "uncertain")
    a = assess(conn, m)
    assert a.label == NEEDS_ATTENTION and [r.sub_type for r in a.open_reviews] == ["uncertain"]
    assert [r.kind for r in a.open_reviews] == ["uncertain"]
    assert a.reasons[0] == (f"Uncertain claim: M{o.memory_id} suggests '22', but the writer was not sure. "
                            "It is waiting for review.")


def test_revalidation_reasons_mean_needs_attention_and_are_shown(conn):
    m = add(conn, PY, "Ops Wiki", "verified", 1).memory_id
    add(conn, PY, "Config Scanner", "verified", 2)
    reason = "Service Atlas · Database host changed after this was last confirmed."
    a = assess(conn, m, revalidation=[reason, "  ", "Revalidation: already prefixed."])
    assert a.label == NEEDS_ATTENTION
    assert a.revalidation == ["Revalidation: " + reason, "Revalidation: already prefixed."]
    assert a.reasons[:2] == a.revalidation
    assert assess(conn, m).label == WELL_SUPPORTED                   # nothing was stored


def test_reviews_for_other_memories_do_not_affect_this_one(conn):
    orion = add(conn, PY, "Ops Wiki", "verified", 1).memory_id
    conflict(conn)                                                   # a conflict about Service Rigel
    assert assess(conn, orion).label == SUPPORTED and assess(conn, orion).open_reviews == []


# ---------------- statuses, extraction basis, unknown ids ----------------

def test_only_active_memories_get_a_label(conn):
    old = add(conn, "Server Lyra uses Python 3.10 in production.", "Ops Wiki", "verified", 1).memory_id
    new = add(conn, "On 2026-01-05, Server Lyra migrated to Python 3.12 in production.", "SRE Lead", "normal", 6)
    assert outcome_kind(new) == ("REPLACE", "supersede")
    rejected = add(conn, "Server Lyra uses Python 2.7 in production.", "Random Blog", "unverified", 7)
    assert outcome_kind(rejected) == ("REJECT", "low_credibility")
    for memory_id, status in ((old, "historical"), (rejected.memory_id, "rejected")):
        a = assess(conn, memory_id)
        assert a.status == status and a.label is None and a.open_reviews == []
        assert a.reasons == [f"Only current memories get a support label; this one is {status}."]
        assert a.label_text == "No label (not a current memory)"
    assert assess(conn, new.memory_id).label == SUPPORTED


def test_extraction_basis_and_estimated_dates_are_reported_but_do_not_change_the_label(conn):
    estimated = add(conn, PY, "Ops Wiki", "verified", 1).memory_id
    dated = add(conn, "Since 2025-01-15 Server Draco runs Python 3.9 in production.", "Ops Wiki", "verified",
                2).memory_id
    a, b = assess(conn, estimated), assess(conn, dated)
    assert a.extraction_method == "rules" and a.extraction_basis == "Read by the built-in rules (no AI)"
    assert a.date_estimated is True and b.date_estimated is False
    assert a.label == b.label == SUPPORTED


def test_saved_claims_and_unknown_ids(conn):
    report = ingest(conn, "App Nimbus uses the httpx library.", "Ops Wiki", "verified", "2026-01-01", mode="demo",
                    demo_claims=[{"entity": "App Nimbus", "attribute": "uses_library", "value": "httpx"}])
    a = assess(conn, report.outcomes[0].memory_id)
    assert a.extraction_method == "demo" and a.extraction_basis.startswith("Saved demo claims")
    assert assess(conn, 999) is None


# ---------------- safety: read-only, no numbers, existing records ----------------

def test_assessing_never_writes(conn):
    current, pending = conflict(conn)
    token, changes = state_token(conn), conn.total_changes
    tables = {t: conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
              for t in ("decisions", "memory_history", "evidence")}
    assess_many(conn, [current, pending, 999], revalidation={current: ["upstream changed"]})
    assert state_token(conn) == token and conn.total_changes == changes
    assert tables == {t: conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for t in tables}


def test_assess_many_skips_unknown_ids_and_passes_reasons_per_memory(conn):
    a = add(conn, PY, "Ops Wiki", "verified", 1).memory_id
    b = add(conn, DB1, "Ops Wiki", "verified", 2).memory_id
    found = assess_many(conn, [a, b, 404], revalidation={b: ["upstream changed"]})
    assert set(found) == {a, b}
    assert found[a].label == SUPPORTED and found[b].label == NEEDS_ATTENTION


def test_labels_are_words_not_numbers(conn):
    m = add(conn, PY, "Ops Wiki", "verified", 1).memory_id
    a = assess(conn, m)
    assert a.label in confidence.LABELS
    numbers = [v for v in vars(a).values() if isinstance(v, float)]
    assert numbers == [], "no probability-like value is produced"
    assert "not a probability" in confidence.DISCLAIMER and len(confidence.RULES) == 3


def test_every_memory_of_the_demo_replay_can_be_assessed():
    # Existing memories carry no extra metadata: everything comes from columns MemoryMesh already stores
    c = db.connect(":memory:")
    for event in demo.load_events():
        demo.run_event(c, event)
    ids = [r[0] for r in c.execute("SELECT id FROM memories ORDER BY id")]
    found = assess_many(c, ids)
    assert set(found) == set(ids)
    for memory_id, a in found.items():
        assert (a.label is not None) == (a.status == "active"), memory_id
        assert a.distinct_sources >= 1 and a.reasons
    c.close()


def test_the_evidence_record_still_has_no_confidence_field(conn):
    m = add(conn, PY, "Ops Wiki", "verified", 1).memory_id
    assert not hasattr(evidence_for(conn, m), "confidence")


def test_each_kind_of_open_problem_is_named_distinctly(conn):
    m = add(conn, "Server Cetus uses Node.js 20 in production.", "Ops Wiki", "verified", 1).memory_id
    uncertain = add(conn, "I think Server Cetus might be on Node.js 22 in production.", "Team Chat", "normal", 2)
    negated = add(conn, "Server Cetus is not running Node.js 20 in production anymore.", "SRE Lead", "normal", 3)
    contradiction = add(conn, "Server Cetus's Node.js went from 20 to 23 in production.", "SRE Lead", "normal", 4)
    a = assess(conn, m, revalidation=["Service Atlas changed."])
    assert {r.memory_id: r.kind for r in a.open_reviews} == {uncertain.memory_id: "uncertain",
                                                              negated.memory_id: "negation",
                                                              contradiction.memory_id: "contradiction"}
    prefixes = [reason.split(":")[0] for reason in a.reasons[:-1]]
    assert sorted(prefixes) == ["Contradiction", "Negation", "Revalidation", "Uncertain claim"]
    assert a.label == NEEDS_ATTENTION
