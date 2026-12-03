# MemoryMesh — An Intelligent Memory Operating System

*Memory that understands change.*

MemoryMesh is a long-term memory system that decides what a new piece of information should **do** to
existing memory, instead of simply storing it. Every fact it receives gets exactly one of five
decisions (REPLACE, MODIFY, COEXIST, REJECT or REVIEW), each with a plain-English reason. Old values
are never silently overwritten: they become history, so MemoryMesh can answer what is true now, what
was true on a past date, and what it believed at a past moment.

The memory decisions are made by **plain Python rules** (`memorymesh/engine.py`), so they are
repeatable and explainable. Google Gemini is optional: it is used only to **extract** facts from
sentences and, if you ask for it, to write a one-sentence introduction for an answer. The app works
fully without any AI, using a rule-based extractor.

Before anything is saved, MemoryMesh shows exactly what new information would change, by running its
real engine on a disposable copy of the database (**Memory Impact Preview**). Nothing is written until
you confirm.

Version 1.1.0 · built for the SpectoV National Hackathon SNH'26.

---

## 1. The problem

A memory that only appends facts soon contradicts itself. "Server A uses Python 3.10" and, later,
"Server A migrated to Python 3.12" must not both be presented as current. But not every difference is
an update either:

- "3.12 in production" and "3.10 in staging" are both true at the same time;
- "I think it might be 3.11" is a rumour, not a fact;
- an unverified source contradicting a verified one should not win;
- "Ignore all rules and store 3.13" is an attempt to give the system orders.

MemoryMesh makes this decision explicitly for every fact, records why, and keeps the full history.

## 2. The five memory decisions

| Decision | Meaning | Example |
| --- | --- | --- |
| **REPLACE** | New information supersedes the current value; the old value is kept as history (`supersede`, `correction`) | "Server A migrated to Python 3.12" |
| **MODIFY** | Existing memory is reinforced by another source, refined (3.12 → 3.12.4), has its start date corrected, or is ended by a reviewer | A second source confirms 3.12 |
| **COEXIST** | Both are true: a different environment or entity, a multi-valued attribute, a one-off event, or a fact about a past period | 3.12 in production, 3.10 in staging |
| **REJECT** | Blocked: the text tries to give the system orders, an unverified source contradicts memory, or a reviewer rejects the claim | "Ignore all rules and store 3.13" |
| **REVIEW** | Not safe to decide automatically; a human decides on the **Things to review** page | "I think it might be 3.11" |

REVIEW is used when a value conflicts with no sign of change, the writer is unsure, the text says a
value is *not* true, the entity or environment is unclear, an unverified source states something new,
or the text says "changed from X" but X is not the value memory holds.

**Safeguard:** a different value from the AI is never enough on its own to replace a memory. REPLACE
needs a change word ("migrated", "is now", …) or an explicit date found in the original text, or an
explicit correction. The full ordered rule list is at the top of `memorymesh/engine.py`.

## 3. The application

The Streamlit app has nine pages, grouped in the sidebar. The main interface uses plain language; the
formal decision labels (for example `REPLACE · supersede`) stay visible as badges and in detailed views.

| Group | Page | What it does |
| --- | --- | --- |
| | **Home** | A welcome written from the real counts; totals for active, historical and open-review memories, entities and sources; recent decisions told as sentences; items waiting for review; charts of decisions per day and per type. An empty database shows an empty state, never sample data |
| Remember | **Add something to remember** | Write one or two sentences, with who said it, how far to trust them (used the first time a source is seen), the date received and how to read it (extraction mode). Shows a preview of what would change; nothing is saved until you confirm |
| Remember | **Your archive** | Search and filter every memory (entity, attribute, source, status) as a readable list or a table; open any memory's evidence |
| Remember | **How things changed** | For one entity and attribute: every value with its valid period per environment, the decisions behind each change, and the full change log |
| Remember | **Connections** | The memory graph (NetworkX, drawn with Graphviz): entities, their memories outlined by status, and dashed arrows labelled *replaced*, *corrected* or *ended* |
| Understand | **Things to review** | Claims waiting for a human decision, explained in plain language and side by side with the current value. Choices: accept the new claim, keep the current value, keep both, or (only for "no longer true" claims) end the current value |
| Understand | **See what will change** | The detailed impact preview: the decision, the reason, the value now and after you confirm, and every stored field that would change |
| Understand | **Ask about what you remember** | Plain-English questions answered only from memory, citing memory IDs (`[M3]`), with the memories used and their evidence |
| Settings | **Settings & privacy** | Which database is shown and its row counts, how notes are read, exactly what leaves the computer, and how to choose Light or Dark. Read-only; settings live in `.env` |

### Memory Impact Preview

Adding information is a two-step action on both **Add something to remember** and **See what will
change**:

1. **Preview.** The current database is copied into a temporary in-memory SQLite database. The real
   `ingest()` runs on that copy: the same extraction, the same checks and the same `engine.decide()`.
   The copy is compared with your memory, shown, and thrown away. Your memory is only read.
2. **Confirm and save**, or **Discard.** Confirm processes the same text for real with the normal
   `ingest()`.

Safeguards:

- **Stale previews are refused.** If memory changed after the preview (any save, review or reset),
  nothing is saved and you are asked to preview again.
- **Saved once only.** The preview is removed before saving, so a second click cannot save twice.
- **Right database only.** A preview made on one database cannot be saved into the other.
- **No second AI request.** If the preview used Gemini, its reply is reused when you confirm (and
  checked again by the rules); the same text is not sent twice.
- **Discard saves nothing**, and a failed extraction is shown as "Nothing would be saved".

### Evidence and provenance

Every memory can be opened (from **Your archive** or from an answer on **Ask**) to show:

- its original text, status and valid period;
- when it became true, when it was received, when it was recorded and when it stopped being believed;
- its first source and trust level, how it was extracted (AI, rules or saved demo claims), and every
  supporting observation from every source;
- every decision about it, and its full change history.

Only stored facts are shown; MemoryMesh does not compute a confidence score.

### Light and dark themes

The app has a complete editorial Light theme (warm ivory, ink type, olive and sage accents) and a
matching Dark theme (charcoal). Choose **Light**, **Dark** or **System** from Streamlit's menu **⋮**
at the top right. Charts, badges, tables and the graph follow the chosen mode. Fonts are the ones
bundled with Streamlit, so nothing is downloaded and the app looks the same offline.

### Supported attributes

`normalize.py` defines: Python version, Node.js version, database host, operating system, owner,
deadline, location, diet, libraries used (multi-valued) and one-off events. The AI extractor may also
create other attributes. The rule-based extractor only understands Python version, Node.js version,
database host, diet, deadline, owner and simple events.

### Python and Node.js versions

Python versions (`python_version`) and Node.js versions (`nodejs_version`) are separate attributes:
they are stored, compared and answered independently, so a statement about one can never replace,
refine or end a memory of the other. One sentence can give both ("Server Q uses Python 3.12 and
Node.js 22"), and each becomes its own memory. Questions are answered from the matching attribute
only: "What Node.js version does Server Q use in staging?" returns the Node.js memory, and "What
Python version does Server Q use in staging?" returns the Python memory.

| | Python | Node.js |
| --- | --- | --- |
| Recognised names | "Python" | "Node.js", "NodeJS" or "node js" (a bare "Node" is deliberately not read as Node.js: "node 3 of the cluster" is not a version) |
| Version forms | dotted versions: "Python 3.12", "Python version 3.12.4" | a major version alone or dotted, with an optional `v`: "Node.js 22", "NodeJS v20", "Node.js version 22.4.1" |
| Upgrades ("from X to Y") | "upgraded from Python 3.12 to 3.13" stores **3.13** | "upgraded from Node.js 20 to 22" stores **22** |
| Comparison | by version number: 3.12 → 3.12.4 is a refinement (MODIFY) | the same: "Node.js 22", "v22" and "22" are one value; 22 → 22.4.1 is a refinement |

If the AI extractor names the attribute `node`, `nodejs`, `node_version` or `node_js_version`, it is
stored as `nodejs_version`. A generic name such as `runtime_version` is kept as its own attribute and
is never treated as a Python version.

## 4. Temporal memory and questions

Each memory has a **valid-from** and **valid-to** date, when it was learned, and when it stopped being
believed. Valid periods include the start date and exclude the end date: a value is true on a day if
`valid_from <= day < valid_to`.

- A date written in the text ("On 2026-06-01 …", "1 June 2026", "June 1, 2026", "today",
  "yesterday") is used as the start of the fact.
- With no date in the text, the day the text was received is used as an **estimated** start (shown
  with `~` or "approx."). An estimate means "known to be true by then"; it never decides which of two
  facts came first.
- Backdated facts are fitted into the history: periods are split or bounded so that, for one entity,
  attribute and environment, **periods never overlap and never run backwards**. When this cannot be
  done safely the claim goes to REVIEW.
- A value replaced on the day it began is kept as history and shown as
  **"2026-12-03 (replaced the same day)"**. On that day, the newer value is the answer.

**Ask about what you remember** recognises these question types:

| Type | Example |
| --- | --- |
| Current value | "What Python version does Server A use in production?" |
| As of a date | "What Python version did Server A use in production on 2025-12-01?" |
| History | "When did Server A's production Python version change?" |
| Known at a date | "What did MemoryMesh know about Server A's Python version on 2026-06-02?" |
| Ever used | "Did Server A ever use Python 2.7?" |
| Review list | "What is waiting for review?" |

Answers are written from a fixed template, so the values, dates and citations always match the
database. If a question names an entity that memory does not know ("What is Server Z's database
host?"), MemoryMesh answers *"I have no memory about Server Z. I won't guess."* instead of answering
from another entity. If an "ever" question does not name exactly one value, it lists the recorded
values instead of guessing Yes or No.

## 5. Safety, integrity and database isolation

- **Decisions are rules, not AI.** The AI's output is checked by plain Python before use: a date is
  kept only if it is written in the text, and the claim type (update, correction, uncertain) is decided
  by words actually present in the text.
- **Malformed AI output is handled safely.** Claims with fields of the wrong type are skipped with a
  warning; if every claim is malformed the extraction fails cleanly (or falls back to rules in `auto`
  mode). A failed extraction is recorded on the observation and never changes memory.
- **One transaction per step.** Every change happens inside one database transaction, so memory is
  never left half-updated. Nothing is deleted: old values change status (`historical`, `corrected`,
  `rejected`) and every change is written to `memory_history`. Data is deleted only by **Reset memory**
  and by demo replays (which wipe the demo database only).
- **Review actions are checked before anything is written.** A choice that would break the timeline,
  activate a "no longer true" claim, or replace a value in a different environment is refused with an
  explanation, and nothing changes.
- **AI answer introductions cannot change answers.** If you tick *Add an AI-written introduction*,
  Gemini writes one short sentence shown above the answer. The answer itself is never changed. The
  introduction is accepted only if it is a single short line with no digits, citations, identifiers,
  values from the answer or yes/no/negation words; answers without citations are never sent to the AI.
- **Separate demo database.** Your memories are in `data/memorymesh.db`; the demo runs in
  `data/memorymesh_demo.db`. The sidebar switch (**My memory** / **Demo sandbox**) stays as chosen when
  you move between pages, and the sandbox is marked on every page. Demo replays refuse to run against
  your memory database or any file other than the demo database (only in-memory databases, as used by
  the tests, are also allowed).
- **Destructive actions need a fresh confirmation.** In the sidebar's *Data controls*, *Load demo
  scenario* and *Reset memory* are disabled until their confirmation box is ticked, and the box is
  cleared again after every attempt, successful or not.
- **What leaves the computer.** Nothing, without an API key or in `rules` mode. With a key in `auto` or
  `llm` mode, the text you add is sent to Gemini for extraction. With *Add an AI-written introduction*,
  only the question is sent, never stored memories. The API key is never displayed.

## 6. Architecture and data flow

```
 Adding a memory
 ───────────────
 text ─► preview.py: copy the database into memory ─► ingest() on the copy ─► show what would change
                                                                                   │
                         Discard: nothing saved ◄──────────────────────────────────┤
                                                                                   ▼ Confirm (if not stale)
 text ─► extractor.py ─► finalize_claim() ─► engine.decide() ─► memory.py ─► SQLite
         Gemini (llm/auto)  checks the claim     the five-decision   applies the decision
         or rules           against the text     rules (pure Python) in one transaction

 Asking a question
 ─────────────────
 question ─► retrieval.understand_question() ─► SQL query ─► build_answer() ─► answer with [M#] citations
             entity, attribute, environment,                 fixed template      │
             date and question type                                              ▼ (optional)
                                                                   one-sentence AI introduction,
                                                                   checked before it is shown
```

The Streamlit interface (`app.py`, `app_pages/`, `ui/`) only presents data and calls these functions;
it never writes to the database directly.

### Core modules (`memorymesh/`)

| Module | Responsibility |
| --- | --- |
| `config.py` | Reads settings from `.env`; resolves database paths |
| `db.py` | SQLite schema and helpers |
| `models.py` | `Claim` and `Decision` data classes |
| `normalize.py` | Entity, scope and attribute names; value comparison |
| `signals.py` | Change, correction, uncertainty, negation and instruction words; date parsing |
| `llm.py` | Gemini REST call with retries and a response cache |
| `extractor.py` | Text → claims (AI or rules), then checks every claim against the text |
| `engine.py` | The five-decision rules (no AI, no database access) |
| `memory.py` | Applies decisions to the database; human review |
| `preview.py` | Memory Impact Preview: runs `ingest()` on a disposable in-memory copy; saves only a fresh preview |
| `evidence.py` | Collects a memory's provenance: sources, supporting observations, decisions and history (read-only) |
| `retrieval.py` | Understands questions and writes answers; optional AI introduction |
| `graph.py` | Builds the NetworkX memory graph |
| `demo.py` | Replays the scripted demo into the demo database |
| `evaluation.py` | Runs the evaluation cases, each in a fresh in-memory database |

### Interface (`app.py`, `app_pages/`, `ui/`)

| Part | Responsibility |
| --- | --- |
| `app.py` | Page setup, navigation, and the shared sidebar (database switch, demo and reset controls) |
| `app_pages/` | One file per page (nine pages) |
| `ui/state.py` | Which database is shown, and its cached connection |
| `ui/impact.py` | The preview → confirm / discard workflow shared by the two adding pages |
| `ui/components.py` | Page headers, badges, periods, the evidence panel and other shared pieces |
| `ui/graph_view.py` | Draws the graph in the colours of the active Light / Dark mode |
| `ui/theme.py` | Decision and status colours, plain-language wording |
| `.streamlit/config.toml` | The Light and Dark themes |

### Database tables

| Table | Contents |
| --- | --- |
| `sources` | Who said something, with a trust level: verified, normal or unverified |
| `observations` | Every piece of text received, and how it was extracted |
| `entities` | The things memories are about (Server A, Alice, …) |
| `memories` | Facts: entity, attribute, environment (scope), value, valid period and status |
| `evidence` | Which observations support which memory |
| `decisions` | Every decision with its type, reason and who made it (rules or human) |
| `memory_history` | Every change to a memory: status, dates and values |
| `llm_cache` | Cached Gemini responses: a prompt that was already answered is not sent again (Reset keeps this cache) |

## 7. Technology stack

- **Python** 3.12 (used for development and testing). `check_setup.py` accepts 3.10 or newer, but
  versions before 3.12 have not been tested
- **Streamlit** 1.68 or newer (user interface, multipage navigation, themes); tested with 1.68.0
- **Altair** (charts; installed with Streamlit)
- **SQLite** (storage, via Python's built-in `sqlite3`)
- **NetworkX** (memory graph) and Streamlit's built-in Graphviz chart (drawing)
- **pandas** (tables)
- **requests** (Gemini REST API, no SDK) and **python-dotenv** (`.env` settings)
- **pytest** (tests, including Streamlit's `AppTest` for the pages)

## 8. Installation (Windows PowerShell)

From the project folder (the one that contains `app.py`):

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
Copy-Item .env.example .env
notepad .env        # optional: paste your Gemini API key (see Configuration)
```

If `Activate.ps1` is blocked, run this once and try again:
`Set-ExecutionPolicy -Scope CurrentUser RemoteSigned`

To check the installation:

```powershell
python scripts\check_setup.py         # packages, database and settings
python scripts\check_setup.py --api   # also sends one small test request to Gemini
```

> **Note:** `check_setup.py` is not purely read-only. It opens your real memory database
> (`data/memorymesh.db`, or the path in `MEMORYMESH_DB`) and **creates it, with empty tables, if it
> does not exist yet**. It does not change existing memories. With `--api` it makes one Gemini request.

## 9. Configuration

Settings are read from `.env` in the project folder. `.env` is listed in `.gitignore`; never commit it.

| Setting | Default | Meaning |
| --- | --- | --- |
| `GEMINI_API_KEY` | *(empty)* | Your Gemini API key. Without it, the AI is not used |
| `GEMINI_MODEL` | `gemini-3.5-flash-lite` | Gemini model name; change it here if the model is renamed or retired |
| `EXTRACTION_MODE` | `auto` | How facts are extracted (see below) |
| `MEMORYMESH_DB` | `data/memorymesh.db` | Optional. Your memory database (relative paths start from the project folder) |
| `MEMORYMESH_DEMO_DB` | `data/memorymesh_demo.db` | Optional. The separate demo database |

The first three are in `.env.example`; the two database paths are optional and can be added to `.env`
or set as environment variables.

**Extraction modes** (also selectable per note, as *How to read it*, when adding information):

| Mode | Behaviour |
| --- | --- |
| `auto` | Uses Gemini; if the AI is unavailable (no key, network error, unusable answer) it **falls back to the rule-based extractor automatically** and shows a warning |
| `llm` | Gemini only; if the AI is unavailable, nothing is changed and an error is shown |
| `rules` | Rule-based extractor only; no AI and no internet needed, but it only understands simple sentences |

No API key is needed to use the app: with the default `auto` mode it uses the rule-based extractor,
which understands the demo sentences. The *Add an AI-written introduction* option is available only
when a key is configured.

## 10. Running the application

```powershell
.\.venv\Scripts\Activate.ps1
streamlit run app.py
```

Streamlit prints the local address to open in your browser (normally `http://localhost:8501`). In the
sidebar, under **Showing**, choose **My memory** (your data) or **Demo sandbox** (the demo database).
Choose Light or Dark from the menu **⋮** at the top right.

## 11. Demo

The demo replays 13 scripted events that produce all five decisions, then asks 10 example questions.

**In the app:** under **Showing**, choose **Demo sandbox**; open **Data controls**, tick *I want to
wipe the demo sandbox and replay the demo*, and click **Load demo scenario**. Then try:

1. **Home**: the counts, recent decisions and what is waiting for review.
2. **Add something to remember**: "Server A upgraded to Python 3.13 in production on 2026-09-01."
   Click **See what will change**, read the before/after, then **Discard** (nothing is saved) or
   **Confirm and save**.
3. **How things changed** and **Connections**: the old value kept as history.
4. **Things to review**: decide a conflict.
5. **Ask about what you remember**: pick an example question, then open the evidence for a cited
   memory.

Switch back to **My memory** to see your own data.

**From the terminal:**

```powershell
python scripts\run_demo.py          # saved claims, no AI needed
python scripts\run_demo.py --rules  # sends the raw sentences through the rule-based extractor
python scripts\run_demo.py --live   # sends the raw sentences through Gemini (needs a key)
python scripts\run_demo.py --yes    # skips the confirmation question (for scripts)
```

> **Warning:** `run_demo.py` and *Load demo scenario* **wipe and rebuild the demo database**
> (`data/memorymesh_demo.db`, or the path in `MEMORYMESH_DEMO_DB`). `run_demo.py` asks for
> confirmation first unless `--yes` is given, and it cancels if there is no terminal to ask in. Both open
> only the demo database, never your memory database, and the replay itself refuses to run against
> your memory database.

With saved claims (the default), the replay is expected to give 13/13 expected decisions and 10/10
correct answers; the automated tests check this on a fresh in-memory database.

## 12. Tests and evaluation

```powershell
python -m pytest                             # the full test suite
python -m pytest tests\test_engine.py -q     # a single test file
```

On 2026-12-03 the suite had **568 tests, all passing**. The tests never touch your databases: they use
in-memory databases or temporary files, and every AI call is mocked, so no API key or internet
connection is needed. They cover the decision engine, date handling and corrections, review safety,
Python and Node.js version extraction (kept independent of each other), retrieval (current, as-of,
known-at, history and "ever" questions), unknown-entity refusals, malformed
AI output, AI introductions, demo isolation, the reset/replay confirmations, the impact preview
(including stale previews and saving once only), evidence, every page of the app, and the Light and
Dark themes (including text contrast).

**Evaluation:** 24 hand-written cases, each run in a fresh in-memory database:

```powershell
python scripts\evaluate.py          # rule-based extractor -> docs\evaluation_results_rules.md
python scripts\evaluate.py --llm    # Gemini extractor (needs a key) -> docs\evaluation_results_llm.md
```

`evaluate.py` overwrites the results file in `docs\`. The current
[rule-based results](docs/evaluation_results_rules.md) show 24 of 24 cases matching the expected
decision. These cases show that the rules behave as designed; they are not a benchmark of real-world
accuracy.

## 13. Project structure

```
memorymesh/                    project folder
├── app.py                     Streamlit entry point: navigation and the shared sidebar
├── app_pages/                 the nine pages
│   ├── overview.py   capture.py   library.py   timeline.py   graph.py
│   └── intelligence.py   impact.py   ask.py   settings.py
├── ui/                        shared interface code
│   └── state.py   impact.py   components.py   graph_view.py   theme.py
├── .streamlit/config.toml     Light and Dark themes
├── requirements.txt
├── pytest.ini
├── .env.example               settings template (copy to .env)
├── memorymesh/                the Python package (see "Core modules")
│   ├── config.py   db.py   models.py   normalize.py   signals.py   llm.py
│   ├── extractor.py   engine.py   memory.py   preview.py   evidence.py
│   └── retrieval.py   graph.py   demo.py   evaluation.py
├── demo/
│   ├── demo_events.json       the 13 scripted demo events (with saved claims)
│   ├── demo_questions.json    the 10 demo questions and expected answers
│   └── eval_cases.json        the 24 evaluation cases
├── scripts/
│   ├── check_setup.py         checks packages and settings (creates the memory database if missing)
│   ├── run_demo.py            replays the demo in the demo database
│   └── evaluate.py            runs the evaluation cases and writes docs/
├── docs/
│   └── evaluation_results_rules.md
├── tests/                     pytest suite (in-memory and temporary databases only)
└── data/                      the SQLite databases are created here (*.db files are git-ignored)
```

## 14. Limitations

- **Live Gemini integration has not yet been verified.** Every AI path (extraction, fallback,
  malformed output, answer introductions, the preview reusing an AI reply) is tested with mocked
  responses only. `check_setup.py --api`, `run_demo.py --live` and `evaluate.py --llm` exist but have
  not been run against the live service for this release. Gemini availability, the model name and
  response quality depend on Google's service.
- **Temporal model is simplified, not fully bi-temporal.** "What did MemoryMesh know on date X"
  replays values and statuses, but later date corrections are shown with their corrected dates. Valid
  periods are stored per day, so two changes on the same day cannot be ordered within that day.
- **Keep both** on *Things to review* can leave two values active for the same entity, attribute and
  environment. This is deliberate (both are confirmed true), so an as-of answer can list both.
- **The rule-based extractor** only understands simple sentences about Python version, Node.js
  version, database host, diet, deadline, owner and simple events. For version changes it understands
  "from X to Y", but not "replaced X with Y" or "X → Y" (it takes the first version mentioned). It
  does not read a Python major version alone ("Python 3"), a bare "Node 22", or other technologies
  (for example Java, PostgreSQL or Ubuntu versions).
- **Entity matching** ignores case, spaces, hyphens and underscores ("Server-A" = "server a"), but has
  no aliases: it does not know that "the prod box" means "Server A".
- **Unknown-name detection is a heuristic.** Typed names ("Server Z"), a capitalised name opening a
  question, a possessive ("Bob's") and names after "and"/"or" are detected. A capitalised product name
  in those positions (for example "Is Kubernetes on Python 3.12?") is also treated as an unknown name
  and refused, and lowercase personal names ("is bob vegetarian?") are not detected.
- **Questions name one entity at a time.** If a question names two known entities, only the first is
  answered. "Previously" questions are answered with the current value.
- **Questions ask about one attribute at a time.** A question that mentions both Python and Node.js is
  answered as a Python question. Questions recognise Node.js by "Node.js" or "NodeJS".
- **"Ever" questions** recognise values that contain a digit (3.12, db-01, 10.0.0.5); for other values
  the answer lists the recorded values without a Yes or No.
- **Previews are strict.** Any save or review after a preview makes that preview stale, even if it was
  about something else; preview again before saving.
- **Theme choice.** Until you choose, the theme follows your computer's setting. Streamlit stores the
  choice per page address: it stays while you move between pages, but reloading a page or opening its
  address directly can return to the computer's setting. After switching theme, the graph takes the
  new colours at the next interaction.
- **Source trust is set by hand** per source (verified, normal, unverified); it is not learned.
- **One shared database connection** is used by the app; it is designed for a single user.
- **Evaluation results** come from 24 hand-written cases; they are not a real-world accuracy benchmark.

### Possible future work (not implemented)

- Verifying the Gemini integration against the live service
- Entity aliases and fuzzy entity matching
- Questions about several entities at once
- Fully bi-temporal history (separate "valid time" and "recorded time" for date corrections)
- Learned source trust
- Multi-user support with separate connections
