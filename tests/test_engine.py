"""Unit tests for the five-decision engine (no database, no AI)."""
from memorymesh.engine import decide
from memorymesh.models import Claim


def row(id=1, value="3.10", scope="production", valid_from="2025-01-10", approx=1,
        attribute="python_version", entity="Server A", source="Ops Wiki"):
    return {"id": id, "value": value, "scope": scope, "valid_from": valid_from, "valid_from_approx": approx,
            "attribute": attribute, "entity_name": entity, "source_name": source}


def claim(value="3.12", scope="production", claim_type="statement", valid_from="2026-06-10", approx=True,
          entity="Server A", attribute="python_version", injection=False):
    return Claim(entity=entity, attribute=attribute, value=value, scope=scope, valid_from=valid_from,
                 valid_from_approx=approx, claim_type=claim_type, injection=injection)


def result(d):
    return f"{d.decision}/{d.sub_type}"


# ---------- REPLACE ----------
def test_replace_when_text_says_it_changed():
    assert result(decide(claim(claim_type="update"), "normal", [row()], [])) == "REPLACE/supersede"


def test_replace_when_explicit_later_date():
    d = decide(claim(valid_from="2026-06-01", approx=False), "normal", [row()], [])
    assert result(d) == "REPLACE/supersede" and d.target_id == 1


def test_replace_on_explicit_correction():
    assert result(decide(claim(claim_type="correction"), "normal", [row()], [])) == "REPLACE/correction"


# ---------- MODIFY ----------
def test_modify_reinforce_same_value():
    assert result(decide(claim(value="3.10"), "verified", [row()], [])) == "MODIFY/reinforce"


def test_modify_reinforce_ignores_formatting():
    assert result(decide(claim(value="Python 3.10"), "verified", [row()], [])) == "MODIFY/reinforce"


def test_modify_refine_more_specific():
    assert result(decide(claim(value="3.10.4"), "normal", [row()], [])) == "MODIFY/refine"


def test_modify_date_correction():
    d = decide(claim(value="3.10", claim_type="correction", valid_from="2025-01-01", approx=False),
               "normal", [row()], [])
    assert result(d) == "MODIFY/date_correction"


# ---------- COEXIST ----------
def test_coexist_new_fact():
    assert result(decide(claim(), "normal", [], [])) == "COEXIST/new_fact"


def test_coexist_production_and_staging_are_not_a_conflict():
    assert result(decide(claim(scope="staging"), "normal", [], [row()])) == "COEXIST/different_scope"


def test_coexist_different_entity():
    assert result(decide(claim(entity="Server B"), "normal", [], [], True)) == "COEXIST/different_entity"


def test_coexist_event_never_changes_preference():
    d = decide(claim(entity="Alice", attribute="event", value="ate chicken", claim_type="event", scope="general"),
               "normal", [], [])
    assert result(d) == "COEXIST/event"


def test_coexist_historical_fact_does_not_become_current():
    d = decide(claim(value="3.8", valid_from="2024-01-01", approx=False), "normal", [row()], [])
    assert result(d) == "COEXIST/historical"


# ---------- REJECT ----------
def test_reject_unverified_contradiction():
    assert result(decide(claim(value="2.7"), "unverified", [row()], [])) == "REJECT/low_credibility"


def test_reject_prompt_injection_even_from_verified_source():
    assert result(decide(claim(injection=True), "verified", [row()], [])) == "REJECT/policy"


# ---------- REVIEW ----------
def test_review_different_value_without_any_change_signal():
    """Safeguard: a different value alone is never enough to replace memory."""
    assert result(decide(claim(), "verified", [row()], [])) == "REVIEW/conflict"


def test_review_uncertain():
    assert result(decide(claim(claim_type="uncertain"), "normal", [row()], [])) == "REVIEW/uncertain"


def test_review_vague_entity():
    assert result(decide(claim(entity="it"), "normal", [row()], [])) == "REVIEW/entity_unclear"


def test_review_missing_scope_when_scoped_values_exist():
    assert result(decide(claim(scope="general"), "normal", [], [row()])) == "REVIEW/scope_unclear"


def test_review_unverified_with_nothing_to_compare():
    assert result(decide(claim(), "unverified", [], [])) == "REVIEW/unverified_new"


def test_every_decision_has_an_explanation():
    d = decide(claim(claim_type="update"), "normal", [row()], [])
    assert "M1" in d.explanation and "historical" in d.explanation


def test_review_negated_statement_is_never_stored_as_fact():
    c = claim(value="3.10")
    c.negated = True
    assert result(decide(c, "verified", [row()], [])) == "REVIEW/negated"
