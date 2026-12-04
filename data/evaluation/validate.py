"""Validate the MemoryMesh evaluation dataset against the real pipeline.

Run from the project root (the folder that contains app.py):

    python data\\evaluation\\validate.py

Every scenario is replayed twice, each time in a fresh in-memory SQLite database:

1. Saved claims: each note's structured claims go through the same checks and decision engine as AI
   output (ingest(mode="demo")). This tests the engine on its own.
2. Sentences: each note's text goes through the rule-based extractor and then the engine
   (ingest(mode="rules")). The extracted claims must equal the saved ones. Notes marked
   rules_extractable: false are only recognised by AI extraction, so their saved claims are used.

For every step it checks the decision and sub-type of each outcome (a note can contain several facts),
the active value before and after the step, and the status of the memory the claim created or resolved.
After the steps it asks the scenario's questions and checks the question type, the date, the facts the
answer must contain and the facts it must not contain.

No database file is opened and nothing is written outside memory. No AI or other network call is
made: the API key is cleared for this run and any HTTP request is blocked. Exit status: 0 when every
expectation holds, 1 when any fails, 2 when the dataset files are invalid.
"""
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]                      # data/evaluation -> project root
sys.path.insert(0, str(ROOT))

import requests                                                              # noqa: E402

from memorymesh import config, db                                            # noqa: E402
from memorymesh.memory import ingest, resolve_review                         # noqa: E402
from memorymesh.normalize import attribute_kind, normalize_scope             # noqa: E402
from memorymesh.retrieval import ask, understand_question                    # noqa: E402

OUTCOME_FIELDS = ("decision", "sub_type", "previous_value", "current_value", "memory_status")


# ---------------- no AI, no network ----------------

def _no_network(*args, **kwargs):
    raise RuntimeError("validate.py makes no network requests")


config.GEMINI_API_KEY = ""                                       # whatever .env holds
requests.sessions.Session.request = _no_network                 # covers requests.post and friends


# ---------------- loading and checking the dataset files ----------------

class DatasetError(Exception):
    pass


def load_dataset():
    def load(name, key):
        path = HERE / name
        try:
            document = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise DatasetError(f"{name}: {exc}") from None
        if not isinstance(document.get(key), list):
            raise DatasetError(f"{name}: no '{key}' list")
        return document, document[key]

    scenarios_doc, scenarios = load("memory_scenarios.json", "scenarios")
    _, decisions = load("expected_decisions.json", "expected_decisions")
    _, questions = load("evaluation_questions.json", "questions")

    steps = [step for s in scenarios for step in s["steps"]]
    ids = ([s["scenario_id"] for s in scenarios] + [st["step_id"] for st in steps]
           + [d["decision_id"] for d in decisions] + [q["question_id"] for q in questions])
    duplicates = sorted({i for i in ids if ids.count(i) > 1})
    if duplicates:
        raise DatasetError(f"duplicate IDs: {duplicates}")
    expected = {d["step_id"]: d for d in decisions}
    step_ids = {st["step_id"] for st in steps}
    if step_ids != set(expected):
        raise DatasetError(f"steps without an expected decision: {sorted(step_ids - set(expected))}; "
                           f"decisions without a step: {sorted(set(expected) - step_ids)}")
    for step in steps:
        outcomes = expected[step["step_id"]]["outcomes"]
        if step["kind"] == "note" and len(step["claims"]) != len(outcomes):
            raise DatasetError(f"{step['step_id']}: {len(step['claims'])} claims but {len(outcomes)} outcomes")
        if step["kind"] == "review" and step["target_step_id"] not in step_ids:
            raise DatasetError(f"{step['step_id']}: unknown target step {step['target_step_id']}")
    unknown = {q["scenario_id"] for q in questions} - {s["scenario_id"] for s in scenarios}
    if unknown:
        raise DatasetError(f"questions for unknown scenarios: {sorted(unknown)}")
    return scenarios_doc, scenarios, expected, questions


# ---------------- replay ----------------

def active_value(conn, entity, attribute, scope):
    """The active value for an entity, attribute and scope: one value, None, or a sorted list for an
    attribute that can hold several values (or if several single values were ever active at once)."""
    values = [r[0] for r in conn.execute(
        "SELECT m.value FROM memories m JOIN entities e ON e.id = m.entity_id WHERE e.name = ? "
        "AND m.attribute = ? AND m.scope = ? AND m.status = 'active' ORDER BY m.value",
        (entity, attribute, normalize_scope(scope)))]
    if attribute_kind(attribute) == "multi":
        return values
    return values[0] if len(values) == 1 else (values or None)


def memory_status(conn, memory_id):
    if memory_id is None:
        return None
    row = conn.execute("SELECT status FROM memories WHERE id = ?", (memory_id,)).fetchone()
    return row[0] if row else None


def check_extraction(step, outcomes) -> list:
    """The rule-based extractor must read exactly the saved claims (dates only where one is written)."""
    problems = []
    for saved, (_, _, _, claim) in zip(step["claims"], outcomes):
        seen = (claim.entity, claim.attribute, claim.value, claim.scope)
        want = (saved["entity"], saved["attribute"], saved["value"], normalize_scope(saved["scope"]))
        if seen != want:
            problems.append(f"extracted {seen}, saved claim says {want}")
        if saved["valid_from"] and (claim.valid_from, claim.valid_from_approx) != (saved["valid_from"], False):
            problems.append(f"extracted date {claim.valid_from} (estimated: {claim.valid_from_approx}), "
                            f"saved claim says {saved['valid_from']}")
    return problems


def run_step(conn, step, expected_outcomes, from_text, memory_ids) -> list:
    """Run one step and return its problems (an empty list when it matches every expectation)."""
    before = [active_value(conn, o["entity"], o["attribute"], o["scope"]) for o in expected_outcomes]
    problems = []
    if step["kind"] == "note":
        use_text = from_text and step["rules_extractable"]
        report = ingest(conn, step["text"], step["source"], step["trust"], observed_at=step["observed_at"],
                        mode="rules" if use_text else "demo", demo_claims=None if use_text else step["claims"])
        if report.error:
            return [f"MemoryMesh reported an error: {report.error}"]
        got = [(o.decision.decision, o.decision.sub_type, o.memory_id, o.claim) for o in report.outcomes]
        if use_text:
            problems += check_extraction(step, got)
        memory_ids[step["step_id"]] = got[0][2] if got else None
    else:
        target = memory_ids.get(step["target_step_id"])
        if target is None:
            return [f"nothing to review: step {step['target_step_id']} produced no memory"]
        decision = resolve_review(conn, target, step["choice"], step["note"])
        got = [(decision.decision, decision.sub_type, target, None)]
    if len(got) != len(expected_outcomes):
        problems.append(f"{len(got)} outcome(s), expected {len(expected_outcomes)}")
    for want, (decision, sub_type, memory_id, _), previous in zip(expected_outcomes, got, before):
        seen = {"decision": decision, "sub_type": sub_type, "previous_value": previous,
                "current_value": active_value(conn, want["entity"], want["attribute"], want["scope"]),
                "memory_status": memory_status(conn, memory_id)}
        for field in OUTCOME_FIELDS:
            if seen[field] != want[field]:
                problems.append(f"{want['attribute']}: {field} is {seen[field]!r}, expected {want[field]!r}")
    return problems


def run_question(conn, question) -> list:
    answer = ask(conn, question["question"])
    query = understand_question(conn, question["question"])
    text = answer.text.lower()
    problems = []
    if query.intent != question["expected_intent"]:
        problems.append(f"read as '{query.intent}', expected '{question['expected_intent']}'")
    date = (question["temporal_context"] or {}).get("date")
    if query.date != date:
        problems.append(f"date {query.date}, expected {date}")
    missing = [fact for fact in question["must_contain"] if fact.lower() not in text]
    forbidden = [fact for fact in question["must_not_contain"] if fact.lower() in text]
    if missing:
        problems.append(f"answer is missing {missing}")
    if forbidden:
        problems.append(f"answer contains {forbidden}")
    if problems:
        problems.append(f"answer was: {answer.text!r}")
    return problems


def run_scenario(scenario, expected, questions, from_text):
    """Returns ({step_id: problems}, {question_id: problems}) for one scenario."""
    conn = db.connect(":memory:")                         # always a fresh, empty, in-memory database
    steps, asked, memory_ids = {}, {}, {}
    try:
        for step in scenario["steps"]:
            try:
                steps[step["step_id"]] = run_step(conn, step, expected[step["step_id"]]["outcomes"], from_text,
                                                  memory_ids)
            except Exception as exc:                      # a crash is a failed step, not a stopped run
                steps[step["step_id"]] = [f"crashed: {type(exc).__name__}: {exc}"]
        for question in questions:
            try:
                asked[question["question_id"]] = run_question(conn, question)
            except Exception as exc:
                asked[question["question_id"]] = [f"crashed: {type(exc).__name__}: {exc}"]
    finally:
        conn.close()
    return steps, asked


# ---------------- report ----------------

def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="backslashreplace")   # any console, any answer text
    try:
        meta, scenarios, expected, questions = load_dataset()
    except DatasetError as exc:
        print(f"Invalid dataset: {exc}")
        return 2
    by_scenario = {s["scenario_id"]: [q for q in questions if q["scenario_id"] == s["scenario_id"]] for s in scenarios}
    print(f"{meta.get('dataset', 'Evaluation dataset')} v{meta.get('version', '?')}: {len(scenarios)} scenarios, "
          f"{sum(len(s['steps']) for s in scenarios)} steps, {len(questions)} questions")
    print("In-memory databases only; no AI or network calls.\n")

    failed_total = 0
    for from_text, title in ((False, "Replay 1 of 2: saved claims (decision engine and checks)"),
                             (True, "Replay 2 of 2: sentences (rule-based extractor, then the engine)")):
        print(title)
        totals = {"scenarios": [0, 0], "steps": [0, 0], "questions": [0, 0]}
        for scenario in scenarios:
            steps, asked = run_scenario(scenario, expected, by_scenario[scenario["scenario_id"]], from_text)
            steps_ok = sum(not p for p in steps.values())
            asked_ok = sum(not p for p in asked.values())
            ok = steps_ok == len(steps) and asked_ok == len(asked)
            totals["scenarios"][0] += ok
            totals["scenarios"][1] += 1
            totals["steps"][0] += steps_ok
            totals["steps"][1] += len(steps)
            totals["questions"][0] += asked_ok
            totals["questions"][1] += len(asked)
            print(f"  {'PASS' if ok else 'FAIL'}  {scenario['scenario_id']}  {scenario['category']:<38}"
                  f"steps {steps_ok}/{len(steps)}   questions {asked_ok}/{len(asked)}")
            for item_id, problems in list(steps.items()) + list(asked.items()):
                for problem in problems:
                    print(f"          {item_id}: {problem}")
            failed_total += (len(steps) - steps_ok) + (len(asked) - asked_ok)
        print("  Total: " + ", ".join(f"{name} {ok}/{count} passed" for name, (ok, count) in totals.items()) + "\n")

    if failed_total:
        print(f"FAILED: {failed_total} step(s) or question(s) did not match the expectations.")
        return 1
    print("PASSED: every expectation matched in both replays.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
