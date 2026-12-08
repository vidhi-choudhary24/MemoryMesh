"""Dependency attributes (Phase 3, step A): stored as ordinary memories, multi-valued, never extracted
from free text. In-memory databases only; saved claims (mode="demo") or rules extraction, no AI."""
import pytest

from memorymesh import db
from memorymesh.extractor import EXTRACTION_PROMPT, extract_with_rules
from memorymesh.memory import ingest
from memorymesh.normalize import (ATTRIBUTES, DEPENDENCY_ATTRIBUTES, attribute_kind, attribute_label,
                                  is_dependency_attribute, normalize_attribute, upstream_attribute, value_key)
from memorymesh.retrieval import understand_question

SUPPORTED = {
    "depends_on_python_version": "python_version",
    "depends_on_nodejs_version": "nodejs_version",
    "depends_on_database_host": "database_host",
    "depends_on_os_version": "os_version",
}


@pytest.fixture
def conn():
    c = db.connect(":memory:")
    yield c
    c.close()


def store(conn, attribute, value, source="Ops Wiki", trust="verified", day=1, entity="App Nimbus", scope=None):
    report = ingest(conn, f"Dependency note {day}.", source, trust, f"2026-01-{day:02d}", mode="demo",
                    demo_claims=[{"entity": entity, "attribute": attribute, "value": value, "scope": scope}])
    assert report.error is None, report.error
    o = report.outcomes[0]
    return o.decision.decision, o.decision.sub_type, o.claim.attribute, o.memory_id


def active_values(conn, entity, attribute):
    return sorted(r[0] for r in conn.execute(
        "SELECT m.value FROM memories m JOIN entities e ON e.id = m.entity_id WHERE e.name = ? AND m.attribute = ? "
        "AND m.status = 'active'", (entity, attribute)))


# ---------------- the attribute table ----------------

def test_exactly_the_four_approved_dependency_attributes_exist():
    assert {a: info["upstream_attribute"] for a, info in DEPENDENCY_ATTRIBUTES.items()} == SUPPORTED


@pytest.mark.parametrize("attribute, upstream", SUPPORTED.items())
def test_dependency_attributes_are_multi_valued_and_name_their_upstream_attribute(attribute, upstream):
    assert attribute_kind(attribute) == "multi"
    assert is_dependency_attribute(attribute) and upstream_attribute(attribute) == upstream
    assert upstream in ATTRIBUTES                                     # it watches an attribute that exists
    assert attribute_label(attribute).startswith("Depends on (")


@pytest.mark.parametrize("attribute", ["depends_on_ruby_version", "depends_on", "favourite_colour", "unknown"])
def test_unknown_attributes_stay_single_valued(attribute):
    assert attribute_kind(attribute) == "single"
    assert not is_dependency_attribute(attribute) and upstream_attribute(attribute) is None


def test_existing_attributes_are_unchanged():
    kinds = {a: attribute_kind(a) for a in ATTRIBUTES}
    assert kinds == {"python_version": "single", "nodejs_version": "single", "database_host": "single",
                     "os_version": "single", "owner": "single", "deadline": "single", "location": "single",
                     "diet": "preference", "uses_library": "multi", "event": "event"}
    assert attribute_label("python_version") == "Python version"
    assert upstream_attribute("python_version") is None


def test_dependency_values_compare_as_entity_names():
    k = value_key("depends_on_python_version", "Server Orion")
    assert k == "server orion"
    for written in ("server-orion", "SERVER  ORION", "Server_Orion.", " Server Orion "):
        assert value_key("depends_on_python_version", written) == k
    assert value_key("depends_on_python_version", "Server Vega") != k
    assert value_key("python_version", "Python 3.12") == "3.12"       # other attributes unchanged
    assert value_key("database_host", "DB-01.") == "db-01"


def test_attribute_names_are_normalised_like_any_other():
    assert normalize_attribute("Depends On Python Version") == "depends_on_python_version"
    assert normalize_attribute("depends-on-database-host") == "depends_on_database_host"


# ---------------- no new natural-language extraction ----------------

def test_dependencies_are_not_offered_to_the_ai_or_to_questions():
    assert not set(DEPENDENCY_ATTRIBUTES) & set(ATTRIBUTES)
    prompt = EXTRACTION_PROMPT.format(attributes=", ".join(ATTRIBUTES), observed_date="2026-01-01", text="x")
    assert "depends_on" not in prompt                                   # the AI prompt (and its cache) is unchanged


def test_the_rule_extractor_does_not_read_dependencies_from_text():
    for text in ("App Nimbus depends on Server Orion for its Python version.",
                 "App Nimbus depends on Server Orion.", "App Nimbus's database host depends on Service Atlas."):
        claims = extract_with_rules(text, [])
        assert not any(c["attribute"].startswith("depends_on") for c in claims), (text, claims)


def test_questions_are_understood_as_before(conn):
    store(conn, "depends_on_python_version", "Server Orion")
    q = understand_question(conn, "What Python version does App Nimbus use?")
    assert q.attribute == "python_version"


# ---------------- through the real decision engine ----------------

def test_several_upstream_entities_coexist(conn):
    assert store(conn, "depends_on_python_version", "Server Orion", day=1)[:3] == \
        ("COEXIST", "new_fact", "depends_on_python_version")
    assert store(conn, "depends_on_python_version", "Server Vega", day=2)[:2] == ("COEXIST", "multi_value")
    assert active_values(conn, "App Nimbus", "depends_on_python_version") == ["Server Orion", "Server Vega"]


def test_the_same_upstream_written_differently_reinforces(conn):
    first = store(conn, "depends_on_python_version", "Server Orion", day=1)[3]
    decision, sub_type, _, memory_id = store(conn, "depends_on_python_version", "server-orion", "Team Chat",
                                             "normal", day=2)
    assert (decision, sub_type, memory_id) == ("MODIFY", "reinforce", first)
    assert active_values(conn, "App Nimbus", "depends_on_python_version") == ["Server Orion"]


def test_each_dependency_attribute_is_independent(conn):
    store(conn, "depends_on_python_version", "Server Orion", day=1)
    assert store(conn, "depends_on_database_host", "Service Atlas", day=2)[:2] == ("COEXIST", "new_fact")
    assert store(conn, "depends_on_nodejs_version", "Server Orion", day=3)[:2] == ("COEXIST", "new_fact")
    assert store(conn, "depends_on_os_version", "Server Orion", day=4)[:2] == ("COEXIST", "new_fact")
    assert active_values(conn, "App Nimbus", "depends_on_python_version") == ["Server Orion"]
    assert active_values(conn, "App Nimbus", "depends_on_database_host") == ["Service Atlas"]


def test_a_spelled_out_attribute_name_is_stored_under_the_dependency_attribute(conn):
    store(conn, "depends_on_python_version", "Server Orion", day=1)
    assert store(conn, "Depends On Python Version", "Server Lyra", day=2)[:3] == \
        ("COEXIST", "multi_value", "depends_on_python_version")


def test_existing_trust_rules_still_apply_to_dependencies(conn):
    # Existing engine behaviour, unchanged: an unverified source cannot add a value where one is stored,
    # and with nothing stored its claim waits for review
    store(conn, "depends_on_python_version", "Server Orion", day=1)
    assert store(conn, "depends_on_python_version", "Server Hydra", "Random Blog", "unverified", day=2)[:2] == \
        ("REJECT", "low_credibility")
    assert store(conn, "depends_on_os_version", "Server Hydra", "Random Blog", "unverified", day=3)[:2] == \
        ("REVIEW", "unverified_new")
    assert active_values(conn, "App Nimbus", "depends_on_python_version") == ["Server Orion"]


def test_an_unknown_dependency_attribute_keeps_single_valued_behaviour(conn):
    assert store(conn, "depends_on_ruby_version", "Server Orion", day=1)[:2] == ("COEXIST", "new_fact")
    assert store(conn, "depends_on_ruby_version", "Server Vega", "Team Chat", "normal", day=2)[:2] == \
        ("REVIEW", "conflict")


def test_scopes_stay_separate_for_dependencies(conn):
    store(conn, "depends_on_database_host", "Service Atlas", day=1, scope="production")
    assert store(conn, "depends_on_database_host", "Service Rigel", day=2, scope="staging")[:2] == \
        ("COEXIST", "different_scope")
