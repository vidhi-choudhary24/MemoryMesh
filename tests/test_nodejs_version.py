"""Node.js versions, and keeping them apart from Python versions.

Reported: "Server Q (staging) uses Node.js 22 as of 2026-12-03." found no facts with the rule-based
extractor. Also found: the AI attribute name "runtime_version" was mapped to python_version, so an AI
reading of "Node.js 22" could have replaced a Python version. Node.js is recognised by its full name
only ("Node.js", "NodeJS", "node js"); a bare "Node 22" is deliberately not read as a version.
In-memory or temporary databases only; every AI reply is mocked.
"""
import datetime
import json
import sqlite3
from unittest import mock

import pytest
import streamlit as st
from streamlit.testing.v1 import AppTest

from memorymesh import config, db
from memorymesh.extractor import extract_with_rules
from memorymesh.memory import ingest
from memorymesh.normalize import attribute_label, is_more_specific, normalize_attribute, value_key
from memorymesh.preview import preview
from memorymesh.retrieval import ask

REPORTED = "Server Q (staging) uses Node.js 22 as of 2026-12-03."


def claims(text):
    return [(c["entity"], c["attribute"], c["value"], c["scope"], c["valid_from"])
            for c in extract_with_rules(text, [])]


def node_values(text):
    return [c["value"] for c in extract_with_rules(text, []) if c["attribute"] == "nodejs_version"]


# ---------------- Extraction (rules) ----------------

def test_the_reported_statement_is_extracted():
    assert claims(REPORTED) == [("Server Q", "nodejs_version", "22", "staging", "2026-12-03")]


@pytest.mark.parametrize("text, value", [
    ("Server Q uses Node.js 22.4.1 in production.", "22.4.1"),
    ("Server Q runs NodeJS v20.", "20"),
    ("Server Q runs Node.js version 18.", "18"),
    ("Server Q uses node js 18.", "18"),
    ("Server Q uses Node.js 22.", "22"),                                    # full stop is not part of the value
    ("Server Q uses Node.js 10.", "10"),                                    # 10 is not cut to 1
    ("Server Q was upgraded from Node.js 20 to 22.", "22"),
    ("Server Q was upgraded from Node.js 20 to Node.js 22 on 2026-12-03.", "22"),
    ("Server Q's Node.js was upgraded from 20 to 22.", "22"),
    ("Server Q migrated to Node.js 22 from Node.js 20.", "22"),
])
def test_node_versions_are_extracted(text, value):
    assert node_values(text) == [value]


def test_scope_and_date_of_an_upgrade_are_kept():
    (claim,) = claims("Server Q (production) was upgraded from Node.js 20 to Node.js 22 on 2026-12-03.")
    assert claim == ("Server Q", "nodejs_version", "22", "production", "2026-12-03")


@pytest.mark.parametrize("text", [
    "Server Q uses Node 22.",                       # bare "node": deliberately unsupported
    "Server Q is node 3 of the cluster.",
    "Server Q runs Node.js.",                       # no version
    "Server Q uses Python 3.12 in staging.",
])
def test_no_node_claim_without_the_full_name_and_a_version(text):
    assert node_values(text) == []


# ---------------- Python stays separate and unchanged ----------------

@pytest.mark.parametrize("text, python, node", [
    ("Server Q uses Python 3.12 and Node.js 22.", "3.12", "22"),
    ("Server Q uses Python 3.12; Node.js went from 20 to 22.", "3.12", "22"),
    ("Server Q uses Node.js 22; Python went from 3.11 to 3.12.", "3.12", "22"),
    ("Server Q's Python 3.12 and Node.js went from 20 to 22.", "3.12", "22"),
    ("Server Q's Python 3.12 and NodeJS went from 20 to 22.", "3.12", "22"),     # no full stop in 'NodeJS'
    ("Server Q's Python 3.12 and node js went from 20 to 22.", "3.12", "22"),
    # dotted Node.js versions look like Python versions: the change must still not be read as Python's
    ("Server Q's Python 3.12 and NodeJS went from 20.1 to 22.3.", "3.12", "22.3"),
    ("Server Q's Python 3.12 and node js went from 20.1 to 22.3.", "3.12", "22.3"),
    ("Server Q's Python 3.12 and Node.js went from 20.1 to 22.3.", "3.12", "22.3"),
    ("Server Q's Node.js 22 and Python went from 3.11 to 3.12.", "3.12", "22"),
    ("Server Q's NodeJS 22 and Python went from 3.11 to 3.12.", "3.12", "22"),
    ("Server Q moved from Python 3.11 to 3.12 and runs Node.js 22.", "3.12", "22"),
])
def test_mixed_sentences_give_each_runtime_its_own_value(text, python, node):
    found = {c["attribute"]: c["value"] for c in extract_with_rules(text, [])}
    assert found == {"python_version": python, "nodejs_version": node}


@pytest.mark.parametrize("text", [
    "Server Q keeps Python, but NodeJS went from 20.1 to 22.3.",
    "Server Q keeps Python, but node js went from 20.1 to 22.3.",
    "Server Q keeps Python; Node.js went from 20.1 to 22.3.",
])
def test_a_node_change_after_a_bare_python_mention_is_not_a_python_change(text):
    # Without the guard, 'python ... from 20.1 to 22.3' was read as a Python upgrade to 22.3
    found = {c["attribute"]: c["value"] for c in extract_with_rules(text, [])}
    assert found == {"nodejs_version": "22.3"}


@pytest.mark.parametrize("text, value", [
    ("Server Z (production) was upgraded from Python 3.12 to Python 3.13 on 2026-12-03.", "3.13"),
    ("Server Z's Python was upgraded from 3.12 to 3.13.", "3.13"),
    ("Server Z uses Python 3.12 in production.", "3.12"),
    ("Server Z switched to Python 3.13 from Python 3.12.", "3.13"),
])
def test_python_extraction_is_unchanged(text, value):
    found = extract_with_rules(text, [])
    assert [(c["attribute"], c["value"]) for c in found] == [("python_version", value)]


# ---------------- Normalization and comparison ----------------

@pytest.mark.parametrize("name", ["nodejs_version", "Node.js version", "node_version", "node", "nodejs",
                                  "Node.js", "node_js_version"])
def test_node_attribute_names(name):
    assert normalize_attribute(name) == "nodejs_version"


@pytest.mark.parametrize("name, expected", [
    ("runtime_version", "runtime_version"),          # was mapped to python_version
    ("Runtime Version", "runtime_version"),
    ("python", "python_version"), ("python_ver", "python_version"), ("Python Version", "python_version"),
])
def test_generic_runtime_is_not_python(name, expected):
    assert normalize_attribute(name) == expected


def test_node_values_compare_by_version_number():
    assert value_key("nodejs_version", "Node.js 22") == value_key("nodejs_version", "v22") == "22"
    assert value_key("nodejs_version", "NodeJS 22.4.1") == "22.4.1"
    assert is_more_specific("22.4.1", "22") and not is_more_specific("22", "22.4.1")
    assert attribute_label("nodejs_version") == "Node.js version"


# ---------------- Engine: decisions on an in-memory database ----------------

def mem(conn, attribute, value):
    return conn.execute(db.MEMORY_SELECT + " WHERE e.name = 'Server Q' AND m.attribute = ? AND m.value = ?",
                        (attribute, value)).fetchone()


def python_rows(conn):
    return [tuple(r) for r in conn.execute("SELECT * FROM memories WHERE attribute = 'python_version' ORDER BY id")]


@pytest.fixture
def conn():
    c = db.connect(":memory:")
    ingest(c, "Server Q uses Python 3.12 in staging.", "Me", "normal", "2026-11-01", mode="rules")
    yield c
    c.close()


def decisions(report):
    return [(o.claim.attribute, o.claim.value, o.decision.decision, o.decision.sub_type) for o in report.outcomes]


def test_the_reported_statement_is_a_new_fact_beside_python(conn):
    before = python_rows(conn)
    report = ingest(conn, REPORTED, "Me", "normal", "2026-12-03", mode="rules")
    assert decisions(report) == [("nodejs_version", "22", "COEXIST", "new_fact")]
    node = mem(conn, "nodejs_version", "22")
    assert (node["status"], node["scope"], node["valid_from"], node["valid_from_approx"]) == \
        ("active", "staging", "2026-12-03", 0)
    assert python_rows(conn) == before


def test_more_precise_node_version_refines(conn):
    ingest(conn, REPORTED, "Me", "normal", "2026-12-03", mode="rules")
    report = ingest(conn, "Server Q uses Node.js 22.4.1 in staging.", "Me", "normal", "2026-12-04", mode="rules")
    assert [(a, v, d) for a, v, d, _ in decisions(report)] == [("nodejs_version", "22.4.1", "MODIFY")]


def test_node_upgrade_replaces_only_node(conn):
    ingest(conn, "Server Q uses Node.js 20 in staging.", "Me", "normal", "2026-11-01", mode="rules")
    before = python_rows(conn)
    report = ingest(conn, "Server Q (staging) was upgraded from Node.js 20 to Node.js 22 on 2026-12-03.",
                    "Me", "normal", "2026-12-03", mode="rules")
    assert [(a, v, d) for a, v, d, _ in decisions(report)] == [("nodejs_version", "22", "REPLACE")]
    assert mem(conn, "nodejs_version", "20")["status"] == "historical"          # kept as history
    assert mem(conn, "nodejs_version", "22")["status"] == "active"
    assert python_rows(conn) == before                                          # Python untouched


def test_node_statements_never_affect_python(conn):
    before = python_rows(conn)
    for text in [REPORTED, "Server Q uses Node.js 22.4.1 in staging.", "Server Q uses Node.js 18 in staging.",
                 "Server Q was upgraded from Node.js 18 to 24 in staging.", "Correction: Server Q uses Node.js 16.",
                 "Server Q uses Node 3.13 in staging."]:
        ingest(conn, text, "Me", "normal", "2026-12-05", mode="rules")
    assert python_rows(conn) == before
    assert ask(conn, "What Python version does Server Q use in staging?").facts[0]["value"] == "3.12"


def test_one_sentence_with_both_runtimes_stores_two_separate_facts(conn):
    report = ingest(conn, "Server Q uses Python 3.12 and Node.js 22 in staging.", "Me", "normal", "2026-12-03",
                    mode="rules")
    assert sorted((a, v, d) for a, v, d, _ in decisions(report)) == \
        [("nodejs_version", "22", "COEXIST"), ("python_version", "3.12", "MODIFY")]


# ---------------- Questions ----------------

def test_questions_about_node_and_python_are_kept_apart(conn):
    ingest(conn, "Server Q uses Node.js 20 in staging.", "Me", "normal", "2026-11-01", mode="rules")
    ingest(conn, "Server Q (staging) was upgraded from Node.js 20 to Node.js 22 on 2026-12-03.",
           "Me", "normal", "2026-12-03", mode="rules")
    node = ask(conn, "What Node.js version does Server Q use in staging?")
    assert node.query.attribute == "nodejs_version" and [r["value"] for r in node.facts] == ["22"]
    python = ask(conn, "What Python version does Server Q use in staging?")
    assert python.query.attribute == "python_version" and [r["value"] for r in python.facts] == ["3.12"]
    past = ask(conn, "What NodeJS version did Server Q use in staging on 2026-11-15?")
    assert past.query.intent == "as_of" and [r["value"] for r in past.facts] == ["20"]
    ever = ask(conn, "Did Server Q ever use Node.js 20?")
    assert ever.query.intent == "ever" and ever.facts and all(r["attribute"] == "nodejs_version" for r in ever.facts)


# ---------------- AI path (mocked; no network) ----------------

def fake_gemini(payload):
    response = mock.Mock(status_code=200)
    response.json.return_value = {"candidates": [{"content": {"parts": [{"text": json.dumps(payload)}]}}]}
    return response


def ingest_with_ai(conn, monkeypatch, attribute, value="22"):
    monkeypatch.setattr(config, "GEMINI_API_KEY", "fake-key")
    claim = {"entity": "Server Q", "attribute": attribute, "value": value, "scope": "staging",
             "valid_from": "2026-12-03", "claim_type": "statement"}
    with mock.patch("memorymesh.llm.requests.post", return_value=fake_gemini({"claims": [claim]})):
        return ingest(conn, REPORTED, "Me", "normal", "2026-12-03", mode="llm")


def test_ai_runtime_version_is_never_stored_as_python(conn, monkeypatch):
    before = python_rows(conn)
    report = ingest_with_ai(conn, monkeypatch, "runtime_version")
    assert [(a, v) for a, v, _, _ in decisions(report)] == [("runtime_version", "22")]
    assert python_rows(conn) == before                                          # was: REPLACE 3.12 by 22
    assert ask(conn, "What Python version does Server Q use in staging?").facts[0]["value"] == "3.12"


@pytest.mark.parametrize("attribute", ["node_version", "Node.js version", "nodejs_version"])
def test_ai_node_names_are_stored_as_nodejs(conn, monkeypatch, attribute):
    before = python_rows(conn)
    report = ingest_with_ai(conn, monkeypatch, attribute, "Node.js 22")
    assert decisions(report) == [("nodejs_version", "Node.js 22", "COEXIST", "new_fact")]
    assert python_rows(conn) == before


# ---------------- Impact preview ----------------

def test_preview_of_the_reported_statement_saves_nothing(conn):
    before = [tuple(r) for r in conn.execute("SELECT * FROM memories")]
    result = preview(conn, REPORTED, "Me", "normal", "2026-12-03", mode="rules")
    assert [(d.decision, d.sub_type, d.value) for d in result.decisions] == [("COEXIST", "new_fact", "22")]
    assert [tuple(r) for r in conn.execute("SELECT * FROM memories")] == before


@pytest.fixture
def paths(tmp_path, monkeypatch):
    real, sandbox = tmp_path / "real.db", tmp_path / "demo.db"
    monkeypatch.setattr(config, "DB_PATH", real)
    monkeypatch.setattr(config, "DEMO_DB_PATH", sandbox)
    monkeypatch.setattr(config, "EXTRACTION_MODE", "rules")
    monkeypatch.setattr(config, "GEMINI_API_KEY", "")
    for path in (real, sandbox):
        c = db.connect(path)
        ingest(c, "Server Q uses Python 3.12 in staging.", "Me", "normal", "2026-11-01", mode="rules")
        c.close()
    st.cache_resource.clear()
    yield real
    st.cache_resource.clear()


def count(path, table="memories"):
    st.cache_resource.clear()
    c = sqlite3.connect(str(path))
    try:
        return c.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
    finally:
        c.close()


def test_preview_page_shows_the_node_fact_and_discard_saves_nothing(paths):
    at = AppTest.from_file(str(config.ROOT / "app.py"), default_timeout=60).run()
    at.switch_page("app_pages/capture.py").run()
    at.text_area[0].set_value(REPORTED)
    at.date_input[0].set_value(datetime.date(2026, 12, 3))
    at.get("form_submit_button")[0].click().run()
    assert not at.exception
    page = " ".join(m.value for m in at.markdown) + " ".join(c.value for c in at.caption)
    assert "COEXIST · new fact" in page and "Node.js version" in page and "No facts were found" not in page
    at.button(key="capture_cancel").click().run()
    assert not at.exception
    assert count(paths) == 1 and count(paths, "observations") == 1             # nothing saved
