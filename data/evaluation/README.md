# MemoryMesh evaluation dataset

A structured, reproducible set of memory scenarios, expected engine decisions and questions for
evaluating MemoryMesh: how its deterministic engine decides what new information does to memory, and
what memory answers afterwards.

**This is evaluation data, not training data.** Nothing here is used to train, fine-tune or prompt a
model. MemoryMesh's decisions come from fixed rules (`memorymesh/engine.py`); Gemini, when enabled,
only proposes claims, which the same rules then check. The dataset describes what those rules are
expected to do, so that a change in behaviour shows up as a difference.

All entities, people, hosts and sources are fictional and every value is synthetic.

## How it relates to the existing evaluation

| Set | What it checks |
| --- | --- |
| `demo/eval_cases.json` (24 cases, `C01`–`C24`) | One input sentence after a short setup; the expected `DECISION/sub_type`. |
| `demo/demo_questions.json` (10 questions) | Questions over the 13-step demo scenario (Server A, Server B, Alice). |
| **`data/evaluation/` (this dataset)** | Multi-step scenarios: the decision for every step, the value before and after it, the status of the memory it produced, human review steps, and questions about current, past, known-at and rejected values. |

This dataset uses its own fictional entities and does not repeat the existing cases. A few engine rules
appear in both (for example a direct contradiction), but here they are checked inside longer histories
and together with the answers they lead to.

## Files

| File | Contents |
| --- | --- |
| `memory_scenarios.json` | 12 scenarios, 48 ordered steps: the notes to store (text, source, trust, date, structured claims) and human review actions. |
| `expected_decisions.json` | 48 records, one per step, with 50 expected outcomes (one note can contain two facts) and why each is correct. |
| `evaluation_questions.json` | 29 questions with the facts each answer must and must not contain. |
| `validate.py` | Replays every scenario against the real MemoryMesh code and checks every expectation (see below). |

Every file has the same top-level metadata (`dataset`, `version`, `synthetic`, `note`) and one list:
`scenarios`, `expected_decisions` or `questions`.

### IDs

| ID | Example | Meaning |
| --- | --- | --- |
| `scenario_id` | `S07` | One scenario. Each scenario starts from an **empty** memory. |
| `step_id` | `S07-03` | Step 3 of scenario S07. Steps run in order. |
| `decision_id` | `D-S07-03` | The expected outcome of step `S07-03`. |
| `question_id` | `Q16` | One question, asked after **all** steps of its scenario. |

## Scenario categories

| Category | Scenario | What it shows | Decisions covered |
| --- | --- | --- | --- |
| `new_memory` | S01 | Facts about unseen entities; a second entity with the same attribute. | COEXIST/new_fact, COEXIST/different_entity |
| `direct_contradiction` | S02 | A normal source contradicts a verified value with no sign of change. | REVIEW/conflict |
| `confirmed_replacement` | S03 | A dated migration replaces a value; an undated contradiction is replaced only after a reviewer accepts it. | REPLACE/supersede, REVIEW/conflict, REPLACE/human_accept |
| `modification` | S04 | The same value from another source; a more specific version. | MODIFY/reinforce, MODIFY/refine |
| `scope_coexistence` | S05 | One attribute with different values in production, staging and development. | COEXIST/different_scope |
| `historical_retrieval` | S06 | A dated timeline, including a value dated before all others; questions about past dates and what was known when. | REPLACE/supersede, COEXIST/historical |
| `backdated_correction` | S07 | A correction of when a change happened; a correction that cannot be applied safely. | MODIFY/date_correction, REVIEW/conflict |
| `ambiguous_information` | S08 | Uncertain wording, an unclear entity, a missing environment, a negation, and change wording the rules do not recognise. | REVIEW/uncertain, REVIEW/entity_unclear, REVIEW/scope_unclear, REVIEW/negated, REVIEW/conflict |
| `rejected_claims` | S09 | An unverified contradiction, instruction-like text, an unverified new claim, a reviewer rejection. | REJECT/low_credibility, REJECT/policy, REVIEW/unverified_new, REJECT/human_reject |
| `provenance` | S10 | Several sources supporting one value, including an unverified one; a source that disagrees. | MODIFY/reinforce, REVIEW/conflict |
| `multiple_technologies` | S11 | Python, Node.js, a database host and libraries of one application; a change to one attribute never touches another. | COEXIST/new_fact, MODIFY/reinforce, REPLACE/supersede, COEXIST/multi_value |
| `unknown_entity_insufficient_evidence` | S12 | Questions about an unknown entity, a mix of a known and an unknown entity, an attribute never recorded, and nothing identifiable. | (questions only) |

Together the scenarios use all five decisions (REPLACE, MODIFY, COEXIST, REJECT, REVIEW) and 19
decision/sub-type pairs.

## Fields

### `memory_scenarios.json` → `scenarios[]`

| Field | Description |
| --- | --- |
| `scenario_id`, `category`, `title`, `description` | Identity and purpose of the scenario. |
| `steps[]` | Ordered steps; each is a `note` or a `review`. |

A **note** step (`kind: "note"`) is one piece of text given to MemoryMesh:

| Field | Description |
| --- | --- |
| `step_id`, `step` | ID and position. |
| `text` | The note exactly as a person would write it. |
| `source` | Who said it (fictional). |
| `trust` | `verified`, `normal` or `unverified`: the trust level of that source. |
| `observed_at` | The date the note was received (`YYYY-MM-DD`). Memory records are timestamped with it. |
| `claims[]` | The facts the note contains, in the form extraction produces: `entity`, `attribute`, `value`, `scope` (`production`, `staging`, `development`, or `null` for none), `valid_from` (a date only when one is written in the text, else `null`) and `claim_type` (`statement`, `update`, `correction`, `uncertain`). MemoryMesh re-checks dates, change words, corrections, uncertainty and negation against the text itself, as it does for AI output. |
| `rules_extractable` | `true` when the built-in rule-based extractor reads the same claims from `text`; `false` when only AI extraction recognises them (2 steps: libraries in S11). |

A **review** step (`kind: "review"`) is a person resolving a claim that is waiting for review:

| Field | Description |
| --- | --- |
| `target_step_id` | The step whose claim is reviewed. |
| `choice` | `accept_new`, `keep_existing`, `keep_both` or `end_current` (as in `memory.resolve_review`). |
| `note` | The reviewer's note. |

Attributes used: `python_version`, `nodejs_version`, `database_host`, `diet`, `uses_library`.

### `expected_decisions.json` → `expected_decisions[]`

| Field | Description |
| --- | --- |
| `decision_id`, `scenario_id`, `step_id` | Which step this describes. |
| `outcomes[]` | One per claim, in the order of the step's `claims`. |
| `outcomes[].entity`, `attribute`, `scope`, `value` | The claim. `scope` is `general` when the note names none. |
| `outcomes[].decision`, `sub_type` | The expected engine decision, e.g. `REPLACE` / `supersede`. |
| `outcomes[].previous_value` | The active value for this entity, attribute and scope **before** the step (`null` if none). |
| `outcomes[].current_value` | The active value **after** the step. For `uses_library`, which can hold several values, both are lists. |
| `outcomes[].memory_status` | Status, after the step, of the memory the claim created or (for a review) resolved: `active`, `historical`, `pending_review` or `rejected`. |
| `rationale` | Why this decision is the correct one under MemoryMesh's rules. |

### `evaluation_questions.json` → `questions[]`

| Field | Description |
| --- | --- |
| `question_id`, `scenario_id`, `question` | The question, asked after all steps of the scenario. |
| `expected_intent` | How MemoryMesh should read the question: `current`, `as_of` (true on a date), `known_at` (known on a date), `history`, `ever` or `review`. |
| `temporal_context` | `{"date": "YYYY-MM-DD"}` for date questions, else `null`. |
| `must_contain` | Facts the answer must include (case-insensitive substrings), as in `demo/demo_questions.json`. |
| `must_not_contain` | Facts the answer must not include, e.g. a rejected or superseded value. |
| `expected_answer` | What a correct answer says, in words. |

## Reproducing the evaluation

Requirements: the project's Python environment (no extra packages). Everything runs in in-memory
SQLite databases: no database file is opened, nothing is written, and no AI call is made.

For each scenario: start from an empty memory, run every step in order (a note with `ingest()`, a review
with `resolve_review()`), compare each outcome with `expected_decisions.json`, then ask the scenario's
questions with `ask()` and check `must_contain` / `must_not_contain`.

There are two ways to feed a note:

- **Saved claims** (`mode="demo"`, `demo_claims=step["claims"]`): tests the engine and the checks on
  their own, exactly as the demo replays its saved claims. Reproducible without the AI.
- **Text only** (`mode="rules"`): tests the rule-based extractor and the engine together. Use it for
  steps with `rules_extractable: true`; for the others use the saved claims.

### Running the validator

In Windows PowerShell, from the project root (the folder that contains `app.py`):

```powershell
.\.venv\Scripts\Activate.ps1          # the project's virtual environment (see the main README)
python data\evaluation\validate.py
```

If your virtual environment is somewhere else, activate that one instead; `validate.py` needs only the
packages in `requirements.txt`.

`validate.py` runs every scenario twice, both times in fresh in-memory databases: first with the saved
claims, then from the sentences. For every step it checks:

- the decision and sub-type of every outcome, including each fact of a note that contains several;
- the active value before the step (`previous_value`) and after it (`current_value`);
- the status of the memory the claim created or the review resolved (`memory_status`);
- in the sentence replay, that the rule-based extractor read exactly the saved claims (entity,
  attribute, value, scope and any written date).

After the steps it asks the scenario's questions and checks the question type (`expected_intent`), the
date (`temporal_context`), `must_contain` and `must_not_contain`.

It prints a PASS or FAIL line per scenario with its steps and questions, every difference found, and
totals for each replay. Exit status: **0** when every expectation holds, **1** when any fails, **2**
when a dataset file is invalid (bad JSON, duplicate IDs, a step without an expected decision, or a
claim count that does not match the outcome count).

It never opens a database file, never writes anything, and makes no AI or network call: the API key is
cleared for the run and any HTTP request is blocked, whatever `.env` contains.

Results are not stored in this folder, and `docs/evaluation_results_rules.md` (written by
`scripts/evaluate.py` for the 24 existing cases) is unrelated to this dataset.

## Scope and limitations

- **AI extraction is not evaluated here.** Saved claims stand in for what extraction produces, so the
  engine is tested deterministically. The two library steps in S11 are recognised only by AI
  extraction; with the text-only method they need their saved claims.
- **Supported wording only.** The rule-based extractor understands simple sentences about Python,
  Node.js, database hosts, diet, deadlines and owners. Operating systems, locations and libraries are
  attributes the engine supports, but only AI extraction recognises them in free text.
- **Change wording.** A change is recognised from words such as "upgraded", "migrated" or "moved".
  "Went from 20 to 23" (S08-06) is not one of them, so the claim is held for review as an unconfirmed
  contradiction. The dataset records this current behaviour on purpose.
- **Review timestamps.** A human review is stamped with the real time it happens, not a scenario date.
  Questions about what MemoryMesh knew on a date (`known_at`) are therefore only used in scenarios
  without review steps.
- **Wording of answers.** Questions check facts as substrings, not exact sentences, so harmless wording
  changes in answers do not count as failures.
- No accuracy or benchmark figures are claimed by this dataset. It defines expected behaviour; any
  result comes from running it.
