"""Stage 4G: dependency-aware Ask (memorymesh.dependency_answers, retrieval, dependency_impact.reach_if_changed).
Temporary databases only; rules extraction; every AI request is blocked and counted.

The guided scenario after Act 2: links M5 (App Nimbus -> Server Orion, every environment), M6 (App Ledger -> App
Nimbus, every environment) and M7 (App Atlas -> Server Orion, staging); Server Orion's Python version 3.11 [M1] was
replaced by 3.12 [M8] (production); M2 (App Nimbus) and M3 (App Ledger) need revalidation.
"""
import contextlib
import json
import re
import time
from unittest import mock

import pytest

from memorymesh import db, demo, dependency_answers as da, dependency_impact as di, dependency_manage as dm
from memorymesh import dependency_scenario as scenario
from memorymesh.memory import ingest
from memorymesh.retrieval import ask, understand_question

import ask_snapshot_cases

WHY = "The deployment manifest shows this."
PY = "depends_on_python_version"


@pytest.fixture(autouse=True)
def no_ai():
    with mock.patch("memorymesh.llm.requests.post") as post:
        yield
    assert post.call_count == 0, "no AI request may be made"


def build(path, acts=2):
    c = db.connect(path)
    check = scenario.Checks(lambda line: None)
    for act in (scenario.act1, scenario.act2, scenario.act3)[:acts]:
        act(c, check)
    assert check.ok
    return c


@pytest.fixture
def ws(tmp_path):
    path = tmp_path / "workspace.db"
    c = build(path)
    yield path, c
    c.close()


@pytest.fixture
def conn(ws):
    return ws[1]


def writer_for(path):
    @contextlib.contextmanager
    def open_writer():
        w = db.connect(path)
        try:
            yield w
        finally:
            w.close()
    return open_writer


def add(c, entity, attribute, value, scope="general", when="2026-04-01"):
    report = ingest(c, f"{entity} {attribute} {value}.", "Platform Team", "verified", when, mode="demo",
                    demo_claims=[{"entity": entity, "attribute": attribute, "value": value, "scope": scope}])
    assert not report.error and len(report.outcomes) == 1
    return report.outcomes[0].memory_id


def text(c, question) -> str:
    return ask(c, question).text


def cited(answer) -> list:
    return [int(m) for m in re.findall(r"\[M(\d+)\]", answer.text)]


def facts(answer) -> list:
    return [r["id"] for r in answer.facts]


def remove_and_edit(path, c, pause=0.0):
    assert dm.commit_change(writer_for(path), dm.prepare_removal(c, 7, "Platform Team", WHY)).ok
    time.sleep(pause)
    edited = dm.commit_change(writer_for(path), dm.prepare_edit(c, 5, "App Atlas", None, None, "Platform Team", WHY))
    assert edited.ok and edited.new_link_id == 9


# ---------------- questions without dependency wording are unchanged ----------------

def test_questions_without_dependency_wording_are_unchanged():
    """45 questions (the 10 Standard demo questions and 35 others: history, previous, before, change, ever, dates,
    review, environments, unknown subjects) parse and are answered exactly as before Stage 4G
    (tests/ask_snapshots.json was made by the code before it)."""
    before = json.loads(ask_snapshot_cases.SNAPSHOTS.read_text(encoding="utf-8"))
    now = ask_snapshot_cases.snapshot()
    assert len(before) == len(now) == 45
    for old, new in zip(before, now):
        assert new == old, old["question"]


def test_the_standard_demo_questions_still_meet_their_checks():
    c = ask_snapshot_cases.demo_memory()
    for q in demo.load_questions():
        answer = text(c, q["question"])
        assert all(s in answer for s in q["must_contain"]), q["question"]
        assert not any(s in answer for s in q["must_not_contain"]), q["question"]
    c.close()


# ---------------- recognising dependency questions ----------------

@pytest.mark.parametrize("question, intent, entity", [
    ("What does App Nimbus depend on?", da.DEPENDS_ON, "App Nimbus"),
    ("What does App Ledger rely on?", da.DEPENDS_ON, "App Ledger"),
    ("What are App Nimbus's dependencies?", da.DEPENDS_ON, "App Nimbus"),
    ("Which applications depend on Server Orion?", da.DEPENDENTS, "Server Orion"),
    ("What relies on App Nimbus?", da.DEPENDENTS, "App Nimbus"),
    ("Who are the dependents of Server Orion?", da.DEPENDENTS, "Server Orion"),
    ("Show the full dependency chain for App Ledger.", da.CHAIN, "App Ledger"),
    ("What would be affected if Server Orion's Python version changed?", da.IMPACT, "Server Orion"),
    ("What would the impact be if Server Orion changed?", da.IMPACT, "Server Orion"),
    ("Which memories depend indirectly on Server Orion's Python version?", da.INDIRECT, "Server Orion"),
    ("Why does App Nimbus need revalidation?", da.WHY, "App Nimbus"),
    ("What needs revalidation?", da.WHY, None),
    ("Which dependencies are currently active?", da.LINKS, None),
    ("List all dependency links", da.LINKS, None),
    ("Which dependency links were removed or edited?", da.PAST, None),
    ("Does App Atlas's dependency apply to production or staging?", da.DEPENDS_ON, "App Atlas"),
    ("Does App Ledger depend on Server Orion?", da.DEPENDS_ON, "App Ledger"),
])
def test_dependency_questions_are_recognised(conn, question, intent, entity):
    q = understand_question(conn, question)
    assert (q.intent, q.entity) == (intent, entity)


@pytest.mark.parametrize("question", [
    "What Python version does App Nimbus use?", "When did Server Orion's Python version change?",
    "What was Server Orion's previous Python version?", "What Python version did App Ledger use before?",
    "Was Server Orion affected?", "Show the history of App Atlas", "What changed?", "Is anything pending?",
    "Which conflicts are unresolved?", "What is App Nimbus's chain of command?",
])
def test_ordinary_questions_keep_their_question_type(conn, question):
    assert understand_question(conn, question).intent in ("current", "history", "review", "as_of", "known_at", "ever")
    assert understand_question(conn, question).entities == [] and understand_question(conn, question).scopes == []


def test_every_environment_a_dependency_question_names_is_kept(conn):
    q = understand_question(conn, "Does App Atlas's dependency apply to production or staging?")
    assert q.scopes == ["production", "staging"]
    assert understand_question(conn, "What depends on Server Orion in prod?").scopes == ["production"]


# ---------------- the ten audit questions (Act 2, then after a removal and an edit) ----------------

def test_the_dependency_workspace_examples_meet_their_checks(conn):
    questions = demo.load_dependency_questions()
    assert len(questions) == 10
    for q in questions:
        answer = text(conn, q["question"])
        assert all(s in answer for s in q["must_contain"]), (q["question"], answer)
        assert not any(s in answer for s in q["must_not_contain"]), (q["question"], answer)


def test_upstream_answer(conn):
    answer = ask(conn, "What does App Nimbus depend on?")
    assert answer.text == ("App Nimbus depends on:\n- App Nimbus depends on **Server Orion** for its Python version in "
                           "every environment [M5]; Server Orion's current Python version: **3.12** (production) [M8]")
    assert facts(answer) == [5, 8]


def test_dependents_answer_with_indirect_ones(conn):
    answer = ask(conn, "Which applications depend on Server Orion?")
    assert answer.text == (
        "These depend directly on Server Orion:\n"
        "- **App Nimbus** depends on Server Orion for its Python version in every environment [M5]\n"
        "- **App Atlas** depends on Server Orion for its Python version in staging [M7]\n\n"
        "Through them, indirectly: App Ledger (2 hops). Ask for the dependency chain of Server Orion to see every link.")
    assert facts(answer) == [5, 7]


def test_chain_answer_is_multi_hop(conn):
    answer = ask(conn, "Show the full dependency chain for App Ledger.")
    assert "- It depends on: App Nimbus (1 hop), Server Orion (2 hops)\n- Depend on it: nothing" in answer.text
    assert facts(answer) == [5, 6]
    down = text(conn, "Show the dependency chain of Server Orion")
    assert "- Depend on it: App Atlas (1 hop), App Nimbus (1 hop), App Ledger (2 hops)" in down


def test_impact_answer_follows_the_engine(conn):
    answer = ask(conn, "What would be affected if Server Orion's Python version changed?")
    assert ("- App Nimbus · Python version = **3.11** (production) [M2], through Server Orion → App Nimbus "
            "(1 hop; link [M5])") in answer.text
    assert ("- App Ledger · Python version = **3.11** (production) [M3], through Server Orion → App Nimbus → "
            "App Ledger (2 hops; links [M5], [M6])") in answer.text
    assert "[M4]" not in answer.text                      # App Atlas's link is for staging, the value is production
    assert sorted(facts(answer)) == [2, 3, 5, 6, 8]


def test_indirect_answer_keeps_only_more_than_one_hop(conn):
    answer = ask(conn, "Which memories depend indirectly on Server Orion's Python version?")
    assert "[M3]" in answer.text and "[M2]" not in answer.text and "1 more depends on it directly" in answer.text


def test_revalidation_answer_gives_the_engine_reason_and_path(conn):
    answer = ask(conn, "Why does App Nimbus need revalidation?")
    reason = di.find_impacts(conn).reasons()[2][0]
    assert f"    - {reason}" in answer.text and "[M5]" in reason
    assert "    - Path: Server Orion → App Nimbus (1 hop; link [M5])" in answer.text
    assert sorted(facts(answer)) == [1, 2, 5, 8]
    ledger = ask(conn, "Why does App Ledger need revalidation?")
    assert "App Ledger depends on Server Orion for its Python version through App Nimbus" in ledger.text
    assert "    - Path: Server Orion → App Nimbus → App Ledger (2 hops; links [M5], [M6])" in ledger.text
    assert sorted(facts(ledger)) == [1, 3, 5, 6, 8]
    everything = ask(conn, "What needs revalidation?")
    assert {2, 3} <= set(facts(everything))
    assert "Nothing about App Atlas needs revalidation now" in text(conn, "Why does App Atlas need revalidation?")
    assert text(conn, "Why does Server Orion need revalidation?") == (
        "Server Orion has no current dependency, so no upstream change can mark it for revalidation.")


def test_links_answer(conn):
    answer = ask(conn, "Which dependencies are currently active?")
    assert answer.text.startswith("3 current dependency links, followed when something changes:")
    assert facts(answer) == [5, 6, 7]


def test_two_environments_filter_nothing_and_label_each_link(conn):
    answer = text(conn, "Does App Atlas's dependency apply to production or staging?")
    assert "for its Python version in staging [M7]" in answer and "You named production and staging" in answer


def test_previous_value_is_still_a_history_question(conn):
    answer = ask(conn, "What was Server Orion's previous Python version?")
    assert answer.query.intent == "history" and facts(answer) == [1, 8]


@pytest.mark.parametrize("pause", [0.0, 1.1])          # the edit in the same second as the removal, or a later one
def test_removed_and_edited_links(ws, pause):
    path, c = ws
    remove_and_edit(path, c, pause)
    past = ask(c, "Which dependency links were removed or edited?")
    lines = [l for l in past.text.splitlines() if l.startswith("- ")]
    assert len(lines) == 2
    # Newest first: the edit can be recorded in the same second as the removal or a later one (then it comes first)
    removed = next(l for l in lines if l.startswith("- [M7] "))
    edited = next(l for l in lines if l.startswith("- [M5] "))
    assert removed.startswith("- [M7] App Atlas depended on Server Orion for its Python version in staging; "
                              "removed by a person on ")
    assert edited.startswith("- [M5] App Nimbus depended on Server Orion for its Python version in every "
                             "environment; edited by a person on ") and ", now [M9]: " in edited
    dates = [re.search(r" on (\d{4}-\d{2}-\d{2})", l).group(1) for l in lines]
    ended = {r["id"]: r["superseded_at"] for r in c.execute("SELECT id, superseded_at FROM memories WHERE id IN (5, 7)")}
    assert [int(re.match(r"- \[M(\d+)\]", l).group(1)) for l in lines] == sorted(
        (5, 7), key=lambda i: (ended[i], i), reverse=True)
    assert dates == sorted(dates, reverse=True)
    assert sorted(facts(past)) == [5, 7, 9]
    assert "[M5]" not in text(c, "Which dependencies are currently active?")
    assert "[M7]" not in text(c, "Which dependencies are currently active?")
    assert text(c, "Which applications depend on Server Orion?") == "No current dependency on Server Orion is recorded."
    assert "**App Atlas**" in text(c, "What does App Nimbus depend on?")
    assert "1 past link is kept as history" in text(c, "What does App Atlas depend on?")
    only_removed = text(c, "Which dependency links were removed?")
    assert "[M7]" in only_removed and "[M5]" not in only_removed
    assert "[M7]" not in text(c, "Which dependency links of App Nimbus were edited?")


def test_past_links_of_one_subject(ws):
    """A subject named in a past-links question keeps only the links it depended through, or that named it."""
    path, c = ws
    remove_and_edit(path, c)
    assert text(c, "Which dependency links of App Ledger were removed or edited?") == (
        "No dependency link involving App Ledger was removed or edited.")
    atlas = ask(c, "Which dependency links of App Atlas were removed or edited?")
    assert set(cited(atlas)) == {7} and facts(atlas) == [7]          # [M7] also appears in its quoted explanation
    nimbus = ask(c, "Which dependency links of App Nimbus were removed or edited?")
    assert sorted(facts(nimbus)) == [5, 9] and "[M7]" not in nimbus.text
    orion = ask(c, "Which dependency links involving Server Orion were removed or edited?")
    assert sorted(facts(orion)) == [5, 7, 9]                       # both named Server Orion as their upstream


def test_after_a_removal_and_an_edit_nothing_ended_is_followed(ws):
    path, c = ws
    remove_and_edit(path, c)
    assert "no current memory would need revalidation" in text(c, "What would be affected if Server Orion's Python "
                                                                  "version changed?")
    chain = text(c, "Show the full dependency chain for App Ledger")
    assert "App Atlas (2 hops)" in chain and "Server Orion" not in chain


# ---------------- environments ----------------

def test_one_environment_keeps_its_own_links_and_those_for_every_environment(conn):
    staging = ask(conn, "Which dependency links are active in staging?")
    assert facts(staging) == [5, 6, 7]
    production = ask(conn, "Which dependency links are active in production?")
    assert facts(production) == [5, 6]
    assert "(Only links that hold in production: its own and those for every environment.)" in production.text
    assert text(conn, "What does App Atlas depend on in production?") == (
        "No current dependency of App Atlas is recorded in production.\n\n"
        "(Only links that hold in production: its own and those for every environment.)")


def test_a_production_question_still_finds_a_link_for_every_environment(conn):
    """Ask's ordinary filter is exact; dependency answers use the engine's rule, so M5 ('general') is found."""
    assert "[M5]" in text(conn, "What does App Nimbus depend on in production?")
    assert understand_question(conn, "What Python version does App Nimbus use in production?").scope == "production"


def test_impact_in_staging_follows_the_staging_link(conn):
    add(conn, "Server Orion", "python_version", "3.10", "staging", when="2026-02-01")
    answer = text(conn, "What would be affected if Server Orion's Python version changed in staging?")
    assert "in staging changed (now **3.10**" in answer and "App Atlas · Python version = **3.11** (staging) [M4]" in answer
    assert "in production changed" not in answer


# ---------------- loops, ignored, pending, unknown, ambiguous, nothing recorded ----------------

def test_a_loop_is_answered_once(conn):
    loop = add(conn, "App Nimbus", PY, "App Ledger")
    chain = text(conn, "Show the full dependency chain for App Nimbus")
    assert "- It depends on: App Ledger (1 hop), Server Orion (1 hop)" in chain
    affected = ask(conn, "What would be affected if Server Orion's Python version changed?")
    assert affected.text.count("[M3],") == 1 and loop in facts(ask(conn, "What does App Nimbus depend on?"))


def test_ignored_links_are_listed_with_their_reason_and_never_followed(conn):
    own = add(conn, "App Nimbus", "depends_on_nodejs_version", "App Nimbus")
    ghost = add(conn, "App Nimbus", "depends_on_database_host", "Server Nowhere")
    answer = ask(conn, "What does App Nimbus depend on?")
    assert (f"- [M{own}] App Nimbus · Depends on (Node.js version) = App Nimbus: not followed. An entity cannot "
            "depend on itself; this record is ignored.") in answer.text
    assert f"- [M{ghost}] App Nimbus · Depends on (database host) = Server Nowhere: not followed. No memory exists " \
           "about 'Server Nowhere', so nothing can change it." in answer.text
    links = text(conn, "Which dependencies are currently active?")
    assert links.startswith("3 current dependency links") and "Recorded but not followed:" in links
    assert text(conn, "What would be affected if App Nimbus's Node.js version changed?") == (
        "App Nimbus has no current Node.js version recorded, so there is no value whose change could be followed.")
    assert text(conn, "What depends on App Nimbus for its Node.js version?") == (
        "No current dependency on App Nimbus is recorded.")


def test_a_link_waiting_for_review_is_not_current(conn):
    with conn:
        conn.execute("UPDATE memories SET status = 'pending_review' WHERE id = 6")
    answer = text(conn, "What does App Ledger depend on?")
    assert answer.startswith("No current dependency of App Ledger is recorded.")
    assert ("- [M6] App Ledger depends on App Nimbus for its Python version in every environment: waiting for "
            "review, not counted as current") in answer
    assert "App Ledger" not in text(conn, "Which applications depend on App Nimbus?").split("Waiting for review")[0]
    assert "[M3]" not in text(conn, "What would be affected if Server Orion's Python version changed?")


def test_a_value_waiting_for_review_is_not_a_current_upstream_value(conn):
    """A conflicting upstream value goes to review: it is neither shown as the upstream's current value nor used as
    a value whose change is forecast."""
    report = ingest(conn, "Server Orion python_version 3.13.", "Platform Team", "verified", "2026-04-01", mode="demo",
                    demo_claims=[{"entity": "Server Orion", "attribute": "python_version", "value": "3.13",
                                  "scope": "production"}])
    waiting = report.outcomes[0].memory_id
    assert conn.execute("SELECT status FROM memories WHERE id = ?", (waiting,)).fetchone()[0] == "pending_review"
    upstream = ask(conn, "What does App Nimbus depend on?")
    assert facts(upstream) == [5, 8] and "3.13" not in upstream.text
    affected = ask(conn, "What would be affected if Server Orion's Python version changed?")
    assert affected.text.count("If Server Orion's Python version") == 1 and "(now **3.12** [M8])" in affected.text
    assert waiting not in facts(affected) and "3.13" not in affected.text


def test_an_unknown_subject_is_refused(conn):
    for question in ("What does App Unknown depend on?", "Which apps depend on Server Zed?"):
        answer = ask(conn, question)
        assert answer.text.startswith("I have no memory about") and not answer.facts


def test_a_question_without_a_subject_asks_which_one(conn):
    answer = ask(conn, "What does it depend on?")
    assert answer.text == ("Which subject do you mean? Name one, for example: 'What does App Atlas depend on?' or "
                           "'What depends on App Atlas?'")
    assert not answer.facts
    empty = db.connect(":memory:")
    assert text(empty, "What depends on it?") == ("No current dependency is recorded in this memory, so there is "
                                                  "nothing to follow.")
    assert text(empty, "Which dependencies are currently active?") == "No dependency link is recorded."
    empty.close()


def test_no_matching_dependency(conn):
    assert text(conn, "What depends on App Ledger?") == "No current dependency on App Ledger is recorded."
    assert text(conn, "What does Server Orion depend on?") == "No current dependency of Server Orion is recorded."
    assert text(conn, "What does App Nimbus depend on for its Node.js version?") == (
        "No current dependency of App Nimbus for its Node.js version is recorded.")
    assert text(conn, "Show the full dependency chain for App Atlas in production") == (
        "App Atlas has no current dependency link in either direction in production.")


def test_two_named_subjects(conn):
    assert "Yes: App Nimbus depends on Server Orion directly [M5]." in text(conn, "Does App Nimbus depend on Server Orion?")
    assert "Yes, indirectly: Server Orion is 2 hops upstream of App Ledger." in text(
        conn, "Does App Ledger depend on Server Orion?")
    assert "No current dependency of Server Orion on App Nimbus is recorded." in text(
        conn, "Does Server Orion depend on App Nimbus?")


def test_long_lists_are_capped_and_say_so(tmp_path):
    c = db.connect(tmp_path / "many.db")
    add(c, "Server Hub", "python_version", "3.12")
    for i in range(da.MAX_LINES + 5):
        add(c, f"Service {i:03d}", PY, "Server Hub")
    answer = text(c, "Which applications depend on Server Hub?")
    assert answer.count("\n- **Service") == da.MAX_LINES and "- … and 5 more not shown." in answer
    c.close()


def test_stored_text_is_escaped_like_every_other_answer(conn):
    add(conn, "App *Bold*", PY, "Server Orion")
    plain = lambda s: str(s).replace("*", "\\*")                                   # noqa: E731
    answer = ask(conn, "Which applications depend on Server Orion?", escape=plain).text
    assert "**App \\*Bold\\***" in answer and "**App *Bold***" not in answer


# ---------------- citations, read only, what-if = the engine ----------------

QUESTIONS = [q["question"] for q in json.loads((ask_snapshot_cases.SNAPSHOTS.parent.parent / "demo" /
                                                "dependency_questions.json").read_text(encoding="utf-8"))] + [
    "What needs revalidation?", "Which dependency links are active in staging?", "Does App Nimbus depend on Server Orion?",
    "Show the dependency chain of Server Orion", "What would be affected if Server Orion changed?"]


def test_every_cited_memory_is_in_the_facts_and_every_fact_is_cited(ws):
    path, c = ws
    for stage in ("act 2", "after a removal and an edit"):
        for question in QUESTIONS:
            answer = ask(c, question)
            if answer.query.intent in da.INTENTS:
                assert set(cited(answer)) == set(facts(answer)), (stage, question)
        remove_and_edit(path, c) if stage == "act 2" else None


def test_asking_never_writes(ws):
    path, c = ws
    before = path.read_bytes()
    for question in QUESTIONS:
        ask(c, question)
    assert path.read_bytes() == before


def reached(items) -> set:
    return {(i.memory_id, tuple(i.path), tuple(i.dependency_ids)) for i in items}


@pytest.mark.parametrize("acts", [2, 3])
def test_what_if_reaches_exactly_what_the_engine_reached_for_every_real_change(tmp_path, acts):
    """For each recorded upstream change, the hypothetical change of the same value reaches the same memories by
    the same paths as find_impacts()/trace() did: flagged, confirmed again since, or recorded after."""
    c = build(tmp_path / "w.db", acts)
    add(c, "App Nimbus", PY, "App Ledger")                       # a loop
    add(c, "Server Orion", "python_version", "3.10", "staging", when="2026-01-04")
    upgrade = ingest(c, "On 2026-05-01, Server Orion migrated to Python 3.13 in staging.", "SRE Lead", "normal",
                     "2026-05-02", mode="rules")                                   # a staging change
    assert not upgrade.error
    result = di.trace(c)
    assert [(x.scope, x.old_value, x.new_value) for x in result.changes][-1] == ("staging", "3.10", "3.13")
    assert any(i.scope == "staging" for i in result.impacts + result.revalidated + result.recorded_after)
    for change in result.changes:
        engine = [i for i in result.impacts + result.revalidated + result.recorded_after if i.change is change]
        what_if = di.reach_if_changed(c, change.entity_id, change.attribute, change.scope, change.memory_id)
        assert reached(what_if) == reached(engine), change
        assert all(i.reason == "" for i in what_if)
    c.close()


def test_what_if_stores_nothing(ws):
    path, c = ws
    before = path.read_bytes()
    found = di.reach_if_changed(c, 1, "python_version", "production", 8)
    assert {i.memory_id for i in found} == {2, 3} and path.read_bytes() == before
