"""Fix 2: Ask reads the environment (scope) from the question, never from inside a stored subject's name.

'The Test Database Server' used to make a production question look like a question about the test
environment, so the answer was filtered to nothing. Facts are stored as structured claims (no AI, no
network); every test uses an in-memory database.
"""
from unittest import mock

import pytest

from memorymesh import db
from memorymesh.memory import ingest
from memorymesh.retrieval import ask, understand_question


def add(conn, entity, attribute, value, scope, date):
    report = ingest(conn, f"{entity} {attribute} {value} {scope}", "Ops", "verified", date, mode="demo",
                    demo_claims=[{"entity": entity, "attribute": attribute, "value": value, "scope": scope}])
    assert not report.error


@pytest.fixture
def conn():
    c = db.connect(":memory:")
    with mock.patch("memorymesh.llm.requests.post") as post:
        add(c, "The Test Database Server", "python_version", "3.13", "production", "2026-12-05")
        add(c, "The Test Database Server", "python_version", "3.11", "test", "2026-12-05")
        add(c, "Inventory Application", "depends_on_python_version", "The Test Database Server", "production",
            "2026-12-05")
        add(c, "Server Test-A", "python_version", "3.10", "production", "2026-12-05")
        add(c, "Server A", "python_version", "3.12", "production", "2026-12-05")
        add(c, "Server A", "python_version", "3.11", "test", "2026-12-05")
    assert post.call_count == 0
    yield c
    c.close()


def values(answer):
    return sorted((r["entity_name"], r["value"], r["scope"]) for r in answer.facts)


def test_production_question_about_the_test_database_server(conn):
    question = "What Python version does The Test Database Server use in production?"
    q = understand_question(conn, question)
    assert (q.entity, q.attribute, q.scope) == ("The Test Database Server", "python_version", "production")
    assert values(ask(conn, question)) == [("The Test Database Server", "3.13", "production")]


def test_the_name_alone_implies_no_scope(conn):
    q = understand_question(conn, "What Python version does The Test Database Server use?")
    assert (q.entity, q.scope) == ("The Test Database Server", None)
    assert values(ask(conn, "What Python version does The Test Database Server use?")) == [
        ("The Test Database Server", "3.11", "test"), ("The Test Database Server", "3.13", "production")]


def test_a_genuine_test_question_about_the_test_database_server(conn):
    question = "What Python version does The Test Database Server use in test?"
    assert understand_question(conn, question).scope == "test"
    assert values(ask(conn, question)) == [("The Test Database Server", "3.11", "test")]


def test_inventory_application_question_applies_no_scope(conn):
    question = "What does Inventory Application depend on?"
    q = understand_question(conn, question)
    assert (q.entity, q.scope, q.scopes) == ("Inventory Application", None, [])
    # Stage 4G: a dependency question also cites the upstream's current value in a compatible environment:
    # the production 3.13, not the 'test' 3.11 (a 'test' read from the name would have found no link at all)
    assert [(r["attribute"], r["value"]) for r in ask(conn, question).facts] == [
        ("depends_on_python_version", "The Test Database Server"), ("python_version", "3.13")]


def test_a_dependency_question_reads_no_environment_from_a_name(conn):
    """Stage 4G: 'The Test Database Server' does not make 'test' an environment of the question (a 'test' filter
    would hide Inventory Application's production link)."""
    question = "What depends on The Test Database Server?"
    q = understand_question(conn, question)
    assert (q.intent, q.entity, q.scope, q.scopes) == ("dependents", "The Test Database Server", None, [])
    assert [(r["entity_name"], r["scope"]) for r in ask(conn, question).facts] == [("Inventory Application",
                                                                                    "production")]
    assert understand_question(conn, "What depends on The Test Database Server in test?").scopes == ["test"]


def test_a_dependency_question_reads_no_attribute_from_a_name(conn):
    """Stage 4G: 'Database' inside 'The Test Database Server' is not the database host attribute of a dependency
    question (a database host filter would hide Inventory Application's Python version link). An attribute named
    outside the name still narrows the answer."""
    question = "What depends on The Test Database Server?"
    q = understand_question(conn, question)
    assert (q.intent, q.entity, q.attribute) == ("dependents", "The Test Database Server", None)
    answer = ask(conn, question)
    assert [(r["entity_name"], r["attribute"], r["value"]) for r in answer.facts] == [
        ("Inventory Application", "depends_on_python_version", "The Test Database Server")]
    assert answer.text.startswith("These depend directly on The Test Database Server:\n- **Inventory Application** "
                                  "depends on The Test Database Server for its Python version in production [M")
    python = understand_question(conn, "Which applications depend on The Test Database Server for Python?")
    assert python.attribute == "python_version"
    assert len(ask(conn, "Which applications depend on The Test Database Server for Python?").facts) == 1
    host = "What depends on The Test Database Server for its database host?"
    assert understand_question(conn, host).attribute == "database_host"
    assert ask(conn, host).text == "No current dependency on The Test Database Server is recorded."


def test_ordinary_questions_about_the_name_are_parsed_as_before(conn):
    """Questions without dependency wording keep the parsing they had before Stage 4G, including reading
    'Database' in the name as the database host (recorded as a limitation, deliberately unchanged here)."""
    for question, attribute in (("What does The Test Database Server use?", "database_host"),
                                ("What Python version does The Test Database Server use?", "python_version")):
        q = understand_question(conn, question)
        assert (q.intent, q.entity, q.attribute, q.scope, q.entities, q.scopes) == (
            "current", "The Test Database Server", attribute, None, [], [])


def test_server_test_a_name_implies_no_scope(conn):
    q = understand_question(conn, "What does Server Test-A use?")
    assert (q.entity, q.scope) == ("Server Test-A", None)
    assert values(ask(conn, "What does Server Test-A use?")) == [("Server Test-A", "3.10", "production")]


def test_unknown_server_test_a_implies_no_scope_as_before():
    empty = db.connect(":memory:")
    try:
        assert understand_question(empty, "What does Server Test-A use?").scope is None
    finally:
        empty.close()


@pytest.mark.parametrize("question, scope, expected", [
    ("What does Server A use in test?", "test", [("Server A", "3.11", "test")]),
    ("What does Server A use in production?", "production", [("Server A", "3.12", "production")]),
    ("What Python version does Server A use in prod?", "production", [("Server A", "3.12", "production")]),
    ("What Python version does Server A use?", None, [("Server A", "3.11", "test"),
                                                      ("Server A", "3.12", "production")]),
])
def test_genuine_scope_words_are_still_detected(conn, question, scope, expected):
    q = understand_question(conn, question)
    assert (q.entity, q.scope) == ("Server A", scope)
    assert values(ask(conn, question)) == expected


def test_host_names_still_name_no_environment(conn):
    assert understand_question(conn, "Does Server A use database host db01.prod.example.com?").scope is None
