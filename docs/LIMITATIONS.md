# MemoryMesh: limitations, boundaries and future work

An honest account of what MemoryMesh does not do, what is known to be imperfect, and what has simply
not been evaluated. For what it does do, see the [README](../README.md); for how it works, see
[ARCHITECTURE.md](ARCHITECTURE.md); for a demonstration that avoids the known issues, see
[DEMO_GUIDE.md](DEMO_GUIDE.md).

Each item is marked with one of three kinds:

| Kind | Meaning |
| --- | --- |
| **Constraint** | A deliberate design boundary of the current implementation; it behaves as designed |
| **Known issue** | Observed behaviour that is imperfect and could be improved |
| **Not evaluated** | Never measured or tested; no claim is made either way |

Contents

1. [Functional limitations](#1-functional-limitations)
2. [User-interface limitations](#2-user-interface-limitations)
3. [Operational and deployment limitations](#3-operational-and-deployment-limitations)
4. [Security and safety boundaries](#4-security-and-safety-boundaries)
5. [Future improvement opportunities](#5-future-improvement-opportunities-not-implemented)
6. [Honest capability statement](#6-honest-capability-statement)

---

## 1. Functional limitations

### Overview

| Area | Limitation | Kind |
| --- | --- | --- |
| Temporal reasoning | Validity and belief periods at day granularity; **not fully bi-temporal** | Constraint |
| Confidence | Three qualitative **support labels**; **not probabilities, not calibrated** | Constraint |
| Source reliability | Trust level **assigned by the person**, fixed when the source is first recorded; never learned | Constraint |
| Context | Structured *entity · attribute · environment*; no aliases, one entity and one attribute per question | Constraint |
| Dependency types | **Four** attributes only: Python version, Node.js version, database host, operating system | Constraint |
| Dependency entry | Structured form (*Link two subjects*) only; **never extracted from text** | Constraint |
| Dependency-aware Ask | **Eight** question types recognised **by wording**, answered from fixed templates | Constraint |
| Standard retrieval | Six question types, rule-based parsing and SQL; **structured retrieval, not RAG** | Constraint |
| Memory graph | Not clickable; hard to read at phone width | Constraint / Known issue |
| Live Gemini | **Not verified** against the live service | Not evaluated |

### Temporal reasoning (not fully bi-temporal)

- Each memory has a validity period (`valid_from`, `valid_to`) and a belief period (`recorded_at`,
  `superseded_at`). "What did MemoryMesh know on date X" replays values and statuses, but a later date
  correction rewrites the start date of the existing row, so it shows the corrected date. A separate
  transaction-time history does not exist.
- Validity is stored per day: two changes on the same day cannot be ordered within that day.
- With no date written in the text, the start is estimated from the day the text was received, and
  estimates never decide which of two facts came first.
- Reviewer actions use the real clock, while notes use the date they were received.
- *Keep both* on **Things to review** can deliberately leave two values active for the same entity,
  attribute and environment.

### Confidence (support labels)

- Labels are **Needs attention**, **Well supported** and **Supported**, chosen by fixed rules from
  sources, trust levels, reviewer confirmations, open reviews and revalidation (`memorymesh/confidence.py`).
- No number is computed, the AI is never asked for one, and the decision engine never reads the labels.
- They are summaries of stored evidence. They are **not calibrated probabilities**, and their accuracy
  has not been measured against real-world outcomes.

### Source reliability

- `verified`, `normal` or `unverified`, chosen by the person when a source is first used. A later note
  naming the same source with another trust level does not change it.
- Trust is not learned, weighted by track record, or updated automatically. The benchmark reports
  adaptive source reliability as not implemented.

### Context and extraction

- The rule-based extractor understands simple sentences about Python version, Node.js version, database
  host, diet, deadline, owner and simple events. It does not read "replaced X with Y", "X → Y", a bare
  "Python 3" or "Node 22", or other technologies (for example Java, PostgreSQL or Ubuntu versions).
- A fact without an environment, where one is expected, may go to REVIEW as *scope unclear*.
- Entity names are matched ignoring case, spaces, hyphens and underscores, but there are **no aliases**
  ("the prod box" is not "Server A").
- Unknown-name detection is a heuristic. A capitalised product name ("Is Kubernetes on Python 3.12?")
  may be refused as an unknown name, and lowercase personal names may not be detected.

### Dependency relationships

- **Four attributes only:** `depends_on_python_version`, `depends_on_nodejs_version`,
  `depends_on_database_host` and `depends_on_os_version` (`normalize.DEPENDENCY_ATTRIBUTES`). There is no
  general "environment" or "uses" dependency.
- **Structured entry only:** links are created with *Link two subjects* (or as structured claims passed to
  `ingest()`). Both extractors refuse dependency claims, and this is tested. "App Nimbus runs on Server
  Orion" is not read as a dependency.
- **Whole-subject flagging:** a change flags every active memory of an affected subject (except its
  dependency links and one-off events), not only the attribute that changed.
- **Shortest path decides** when two paths with different environments reach the same subject.
- **Earlier changes stay listed:** each upstream change after the last confirmation is a separate reason,
  even if its value has since been replaced.
- The dependent subject of an existing link cannot be changed; remove the link and add another. Removed
  and edited links are kept as history, never erased.
- MemoryMesh does not judge whether a change actually breaks a dependent value; a person decides.

### Dependency-aware Ask

- Eight question types (depends on, dependents, chain, impact, indirect, why, current links, removed or
  edited links), recognised by wording (`memorymesh/dependency_answers.py`). Phrasings such as "What sits
  under App Nimbus?" are not recognised.
- The subject is the first known subject named. "What would be affected" follows the current value, not
  a value named in the question ("if Server Orion moved to 3.13").
- A question without dependency wording lists an ignored link (for example a self-dependency) as an
  ordinary fact.

### Standard retrieval

- Six question types (current, as of a date, history, known at a date, ever, review list), parsed by rules
  and answered by SQL from fixed templates with `[M#]` citations (`memorymesh/retrieval.py`).
- **Not RAG:** no model reads retrieved memories or writes the answer. **No embeddings or vector search.**
- One entity and one attribute per question. "Previously" questions are answered with the current value.
  "Ever" questions give Yes or No only for values containing a digit.

### Memory graph

- Drawn with Streamlit's Graphviz chart, which reports no clicks: a node is inspected by choosing it under
  **Inspect**.
- Filtering to one subject hides dependencies *on* it unless *With its dependency chain* is chosen.
- Dependency analysis runs again each time the graph is shown; nothing is cached in the database.
- At phone width the graph is scaled down and hard to read (section 2).

### Live Gemini integration (not evaluated)

- Every AI path (extraction, fallback, malformed output, answer introductions, reuse of a previewed AI
  reply) is tested with **mocked replies only**. `check_setup.py --api`, `run_demo.py --live` and
  `evaluate.py --llm` exist but have not been run against the live service for this release.
- Extraction quality, latency and token usage with Gemini have **not been measured**. Availability and the
  model name depend on Google's service.

---

## 2. User-interface limitations

These were observed in automated browser checks on temporary databases in December 2026: an end-to-end
check of every page and workflow, and, after the visual redesign of the interface, a check of all 17
pages at phone width (390 px) in the dark and light themes. None of them stops a feature from working.
Whether an item predates the visual redesign is stated only where it is known.

| Issue | Details | Kind | Workaround |
| --- | --- | --- | --- |
| **Ask example pills can stop responding** | After a couple of rounds of clicking example question pills, further clicks may not fill the question. Observed before the visual redesign | Known issue | Type the question into **Your question** and click **Ask** |
| **Some Dependency workspace headings differ from the menu labels** | Three pages reuse Standard page files: **Add or link subjects** shows "Add something to remember", **Dependency graph** shows "Connections", and **Ask about dependencies** shows "Ask about what you remember". This comes from the shared page files, which predate the visual redesign | Known issue | Navigate by the sidebar labels |
| **The graph is hard to read at phone width** | At 390 px the graph is scaled to fit, so labels become small. There is no sideways overflow | Known issue | Use a wider screen, or filter the graph to one subject |
| **Some controls are small** | At 390 px, up to six buttons or inputs per page measured under 24 px in one dimension (for example icon buttons and segmented choices). Most are Streamlit's standard widget sizes | Known issue | None needed on desktop. Whether these sizes predate the visual redesign was not measured |
| **Long pages on phones** | At 390 px several pages are long: Home about 4,500 px, Impact & revalidation about 3,600 px, Dependency overview about 3,400 px, Your archive about 3,000 px. All 17 pages showed no horizontal overflow in dark and light | Known issue | Scroll; the sidebar navigation is always available |
| **Theme choice may reset** | Until chosen, the theme follows the computer. Streamlit stores the choice per page address, so reloading or opening an address directly can return to the computer's setting; the graph takes new colours at the next interaction | Constraint (Streamlit) | Choose the theme again from the menu **⋮** |
| **Previews are strict** | Any save or review after a preview makes it stale, even if unrelated | Constraint (safety) | Preview again |
| **Revalidation is not shown everywhere** | It appears on the Dependency overview, Impact & revalidation, Ask, the Evidence panel and the graph; not on the Standard Home, How things changed, Things to review or the adding pages | Constraint | Use the Dependency workspace pages |

Accessibility beyond text contrast (which the test suite checks in both themes), screen-reader behaviour
and keyboard-only navigation have **not been evaluated**.

---

## 3. Operational and deployment limitations

| Area | Status | Kind |
| --- | --- | --- |
| **Local Streamlit application** | Runs on one computer with `streamlit run app.py`; tested on Windows 11 with Python 3.12 | Constraint |
| **SQLite storage** | One SQLite file per store; one shared connection per database in the app process | Constraint |
| **Single-user design** | One app-wide write lock per Streamlit process. There is no authentication, user accounts or per-user data separation | Constraint |
| **Distributed or multi-user deployment** | Never built or demonstrated; no cloud deployment configuration is included | Not evaluated |
| **Large-scale performance** | Measured offline, in-process, rules-only, at **100 and 1,000 notes** on one laptop ([BENCHMARKS.md](BENCHMARKS.md)). Larger memories, browser latency and latency with Gemini are not measured. Support labels for every memory grew faster than memory size in that run | Not evaluated beyond 1,000 notes |
| **Other operating systems and Python versions** | Developed and tested on Windows 11 and Python 3.12; `check_setup.py` accepts 3.10+, but older versions and other systems were not tested | Not evaluated |
| **Workspace isolation** | Three separate database files. The Dependency workspace is refused if it collides with another store or a protected file, and both Standard stores are refused if they are the same file. Paths come from settings, not from the interface | Constraint |
| **Review later on older databases** | Needs schema version 1 (`review_deferrals`). A database created before migration 1 does not offer it until an explicit migrated copy is made with `scripts\migrate.py copy`. Opening a database never migrates it | Constraint |
| **Guided dependency example** | Loads only into an empty, unprotected Dependency workspace file | Constraint |
| **No in-app reset for the Dependency workspace** | To start again, point `MEMORYMESH_DEPENDENCY_DB` at a new file | Constraint |
| **Evaluation scope** | 24 hand-written decision cases, a 13-event scripted demo, and a 12-scenario dataset. These are not a real-world accuracy benchmark | Constraint |

---

## 4. Security and safety boundaries

MemoryMesh has implemented protections against **accidental data loss and unsafe automated
changes**. It has **not** had a formal security audit, penetration test or certification of any kind,
and it is not designed for untrusted networks or multiple users.

### Implemented protections

| Protection | What it does | Where |
| --- | --- | --- |
| **Protected database files** | The Dependency workspace is refused if its path is `data/memorymesh.db`, `data/memorymesh_demo.db`, `data/dependency_demo.db` or `data/dependency_demo_sandbox.db`, a file created by `scripts/dependency_demo.py`, or either Standard store | `memorymesh/workspaces.py` |
| **Demo replay guard** | The scripted demo wipes and rebuilds only the configured demo database (or an in-memory one) | `memorymesh/demo.py` |
| **Guided example guard** | Builds and checks the example in memory first, then copies it in one transaction, only into an empty, unprotected file | `memorymesh/dependency_scenario.py` |
| **Write lock and transactions** | One re-entrant app-wide lock for each complete write. Each write is a single SQLite transaction; revalidation and link changes use `BEGIN IMMEDIATE` and re-check their preconditions before committing | `ui/state.py`, `it_changed.py`, `revalidation.py`, `review_later.py`, `dependency_manage.py` |
| **No silent overwrites** | Values are closed and kept as history; every change is in `memory_history`. Data is deleted only by **Reset memory** or a demo replay, both needing a fresh confirmation tick | `memorymesh/memory.py`, `app.py` |
| **Append-only deferrals** | `review_deferrals` refuses `UPDATE` and `DELETE` with database triggers | `memorymesh/schema.py` |
| **Stale-preview refusal** | A save is refused if the database changed since its preview | `memorymesh/preview.py` |
| **Instruction-like text** | Text that tries to give the system orders is rejected (REJECT · policy) | `memorymesh/engine.py` |
| **Rules-only mode** | With `EXTRACTION_MODE=rules` or no API key, nothing leaves the computer | `memorymesh/extractor.py`, `memorymesh/llm.py` |

### Optional AI boundaries

- The AI only reads text into claims; every claim is checked against the original text, and the
  rule-based engine decides. A different value from the AI is never enough on its own to replace a memory.
- The optional answer introduction is sent only the question, never stored memories, and is refused
  unless it is one short line without values, digits, citations or yes/no words. It cannot change the
  answer.
- With an API key in `auto` or `llm` mode, the **text of each note is sent to Google Gemini**. The API key
  is read from `.env`, which `.gitignore` excludes, and is never displayed.

### Not provided

- No authentication, authorisation, encryption at rest or audit-log tamper evidence; the benchmark
  reports a tamper-evident audit log as not implemented.
- No protection against someone with access to the computer editing the SQLite files directly.
- Rejecting instruction-like text is a rule-based safeguard, not a complete defence against
  prompt-injection in the optional AI path.

---

## 5. Future improvement opportunities (not implemented)

**None of the following exists in the current release.** They are directions that follow from the
limitations above.

| Area | Possible improvement |
| --- | --- |
| Temporal modelling | Fully bi-temporal history, with separate valid time and recorded time, so date corrections keep the original belief; ordering within a day |
| Confidence | Labels checked against real outcomes; possibly calibrated scores, if evidence supports them |
| Source reliability | Trust learned from a source's record, with the person able to override it |
| Dependencies | More dependency attributes; flagging only memories related to the changed attribute; dependency extraction from text, with preview and confirmation |
| Natural-language understanding | Entity aliases and fuzzy matching; more sentence forms; questions about several entities or attributes at once |
| Retrieval | More flexible question handling, while keeping answers grounded in stored records and citations |
| Graph and mobile layout | A clickable graph; incoming dependencies when filtered; a phone-friendly graph view; larger touch targets; shorter mobile pages; revalidation markers on more pages |
| Interface defects | Fix the Ask example pills; align Dependency workspace headings with their menu labels |
| Deployment | Multi-user support with separate connections and accounts; a server database; a documented deployment |
| Scale | Benchmarks beyond 1,000 notes, and through the browser |
| AI integration | Verification against the live Gemini service, with measured quality, latency and token use |
| Operations | An in-app way to start a fresh Dependency workspace; a tamper-evident audit log |

---

## 6. Honest capability statement

**MemoryMesh today is a working, rules-first, conflict-aware and dependency-driven memory system.** It
records structured facts with temporal history and provenance. It gives every new piece of information
one of five explained decisions. It traces changes along dependency links, multi-hop and
environment-aware, and asks a person to revalidate what a change may have made out of date. It does all
of this deterministically, offline and without any AI model.

It is **not** a fully autonomous, general-purpose AI memory platform. It does not:

- understand arbitrary natural language;
- learn how reliable its sources are;
- compute calibrated confidence;
- model time fully bi-temporally;
- run as a verified multi-user or cloud service.

Its optional AI integration has not been verified against the live service. Within those boundaries,
every decision, answer and flag can be traced to the stored records and the rule that produced it.
