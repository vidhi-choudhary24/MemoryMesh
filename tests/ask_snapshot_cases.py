"""Questions whose parsing and answers must stay exactly as they were before Stage 4G (dependency-aware Ask).

Two memories, both built in memory from fixed data: the Standard demo (demo/demo_events.json) and the guided
dependency scenario after Act 2 (memorymesh.dependency_scenario). Only questions without dependency wording are
listed: Stage 4G changes nothing for them. tests/ask_snapshots.json holds what the code before Stage 4G returned
(made by snapshot(); see tests/test_dependency_ask.py::test_questions_without_dependency_wording_are_unchanged).
"""
import json
from pathlib import Path

SNAPSHOTS = Path(__file__).with_name("ask_snapshots.json")
QUERY_FIELDS = ("question", "entity", "attribute", "scope", "date", "value", "value_candidates", "unknown_entities",
                "intent")

DEMO_EXTRA = [
    "When did Server A's Python version change?",
    "What was Server A's previous Python version?",
    "What Python version did Server A use before?",
    "Show the history of Server A's Python version",
    "What Python version does Server A use in staging?",
    "What Python version does Server A use in production or staging?",
    "Did Server A ever use Python 3.12?",
    "Did Server B ever use Python 3.11?",
    "What did MemoryMesh know about Server A's Python version on 2026-01-01?",
    "What Python version did Server A use on 2026-03-01?",
    "What is Server A's database host in production?",
    "Is anything waiting for review?",
    "Which conflicts are unresolved?",
    "What does Server A use?",
    "What Python version does Server Z use?",
    "Is Alice or Bob vegetarian?",
    "What changed?",
    "What is the deadline?",
    "Who owns Server A?",
    "Where is Alice located?",
]
SCENARIO = [
    "What Python version does App Nimbus use?",
    "What Python version does Server Orion use in production?",
    "When did Server Orion's Python version change?",
    "What was Server Orion's previous Python version?",
    "What Python version did Server Orion use before?",
    "Did Server Orion ever use Python 3.11?",
    "What Python version did App Ledger use on 2026-02-01?",
    "What did MemoryMesh know about Server Orion's Python version on 2026-02-15?",
    "What does App Nimbus use?",
    "What does App Atlas use in staging?",
    "Tell me about App Ledger",
    "What is waiting for review?",
    "What Python version does App Unknown use?",
    "History of App Nimbus",
    "What changed for Server Orion?",
]


def demo_memory():
    from memorymesh import db, demo
    conn = db.connect(":memory:")
    for event in demo.load_events():
        demo.run_event(conn, event)
    return conn


def scenario_memory():
    from memorymesh import db, dependency_scenario as scenario
    conn = db.connect(":memory:")
    check = scenario.Checks(lambda line: None)
    scenario.act1(conn, check)
    scenario.act2(conn, check)
    assert check.ok
    return conn


def cases():
    from memorymesh import demo
    return ([("demo", q["question"]) for q in demo.load_questions()] + [("demo", q) for q in DEMO_EXTRA]
            + [("scenario", q) for q in SCENARIO])


def snapshot() -> list:
    """[{memory, question, query, text, facts}] for every case, from the code being run."""
    from memorymesh.retrieval import ask, understand_question
    conns = {"demo": demo_memory(), "scenario": scenario_memory()}
    found = []
    try:
        for memory, question in cases():
            conn = conns[memory]
            q = understand_question(conn, question)
            answer = ask(conn, question)
            found.append({"memory": memory, "question": question,
                          "query": {f: getattr(q, f) for f in QUERY_FIELDS},
                          "text": answer.text, "facts": [r["id"] for r in answer.facts]})
    finally:
        for conn in conns.values():
            conn.close()
    return found


if __name__ == "__main__":                       # writes tests/ask_snapshots.json from the code being run
    SNAPSHOTS.write_text(json.dumps(snapshot(), indent=1, ensure_ascii=False) + "\n", encoding="utf-8",
                         newline="\n")
    print(f"wrote {SNAPSHOTS}")
