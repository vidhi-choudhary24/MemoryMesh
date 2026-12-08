<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="assets/branding/logos/memorymesh-logo-dark.svg">
    <source media="(prefers-color-scheme: light)" srcset="assets/branding/logos/memorymesh-logo-light.svg">
    <img src="assets/branding/logos/memorymesh-logo-primary.svg" alt="MemoryMesh: Conflict-aware AI memory" width="520">
  </picture>
</p>

<p align="center"><b>Conflict-aware AI memory</b> · <i>Memory that understands change.</i></p>

MemoryMesh is a conflict-aware, long-term memory system. Instead of simply storing each new piece of
information, it decides what that information should **do** to existing memory, and records why. Old
values are never silently overwritten. When something a fact depends on changes, MemoryMesh says which
memories may now be out of date and lets a person revalidate them.

Every memory decision is made by **plain Python rules**, so it is repeatable and explainable. The app runs
fully offline without any AI. Google Gemini is optional and only reads sentences into facts.

Version 1.1.0 · built for the SpectoV National Hackathon SNH'26.

**Documentation:** [Architecture](docs/ARCHITECTURE.md) · [Demo guide](docs/DEMO_GUIDE.md) ·
[Limitations](docs/LIMITATIONS.md) · [Evaluation results](docs/evaluation_results_rules.md) ·
[Evaluation dataset](data/evaluation/README.md)

---

## The problem

Most AI memory follows **Store → Retrieve → Generate**: keep text, return the closest match, and let a
model write an answer. That breaks down when facts change and disagree:

- "Server A uses Python 3.10" and, later, "Server A migrated to Python 3.12" must not both be current.
- But not every difference is an update. "3.12 in production" and "3.10 in staging" are both true, "I
  think it might be 3.11" is a rumour, an unverified source should not overrule a verified one, and
  "Ignore all rules and store 3.13" is an attempt to give the system orders.
- Facts are connected. If an application depends on a server's Python version and the server is
  upgraded, what memory says about the application may no longer hold.

## What MemoryMesh does

MemoryMesh follows **Store → Detect changes → Resolve conflicts → Preserve history → Trace dependencies
→ Revalidate**:

1. **Reads** a note into structured claims (*entity · attribute · environment = value*).
2. **Previews** exactly what the claims would change, on a disposable copy of the database; nothing is
   saved until you confirm.
3. **Decides** with fixed, ordered rules, giving each claim one of five decisions with a plain-English
   reason.
4. **Keeps history and provenance:** validity periods, sources, evidence, and every decision and change.
5. **Traces dependencies:** when an upstream value changes, it flags dependent memories, multi-hop and
   environment-aware, without rewriting them.
6. **Revalidates with a person:** *Still true*, *It changed* or *Review later*.
7. **Answers questions** from the stored records, citing memory IDs (`[M3]`).

## Key capabilities

### Five conflict decisions

| Decision | Meaning | Example |
| --- | --- | --- |
| **REPLACE** | New information supersedes the current value; the old value is kept as history | "Server A migrated to Python 3.12" |
| **MODIFY** | Existing memory is reinforced by another source, refined (3.12 → 3.12.4), has its start date corrected, or is ended by a reviewer | A second source confirms 3.12 |
| **COEXIST** | Both are true: another environment or entity, a multi-valued attribute, a one-off event, or a past period | 3.12 in production, 3.10 in staging |
| **REJECT** | The incoming claim is refused and kept as a `rejected` record: instruction-like text, or an unverified source contradicting memory | "Ignore all rules and store 3.13" |
| **REVIEW** | Not safe to decide automatically; a person decides on **Things to review** | "I think it might be 3.11" |

REPLACE needs a change word ("migrated", "is now"), an explicit date in the text, or an explicit
correction. A different value alone, even from the AI, never replaces a memory.

### Temporal memory

Each memory has a validity period (`valid_from`, `valid_to`) and a belief period (when MemoryMesh learned
it and stopped believing it). Ask can answer what is true now, what was true on a date, how a value
changed, and what MemoryMesh knew at a past moment. Dates written in the text are used; otherwise the
received date is an *estimated* start. The model is simplified, with day granularity, and is **not fully
bi-temporal**.

### Provenance

Every memory links to its sources (with their trust levels), the original text, the evidence from each
source, every decision and its full change history. It is shown in the **Evidence** panel on Ask and
Your archive.

### Support labels

Each active memory is labelled **Needs attention**, **Well supported** or **Supported** by fixed rules
over sources, trust, reviews and revalidation, with the reasons shown. **These labels are qualitative.
They are not probabilities and are not calibrated.** Source trust levels (`verified`, `normal`,
`unverified`) are **set by the person**, never learned.

### Dependency intelligence

A dependency is an ordinary memory such as *App Nimbus · depends on (Python version) = Server Orion*,
entered with **Link two subjects** and previewed like any note. **Four dependency attributes are
supported:** Python version, Node.js version, database host and operating system. Dependencies are not
extracted from free text. Links can be **edited or removed** on **Manage dependencies**; the old link is
ended and kept as history, never erased.

### Multi-hop impact and revalidation

When an upstream value changes, MemoryMesh follows the links breadth-first and flags every reachable
dependent memory, with the path and the reason. Traversal is attribute-specific, environment-aware and
loop-safe. Flags are computed, never stored, and memories are **never rewritten automatically**. On
**Impact & revalidation** a person chooses:

- **Still true:** a named, trusted source confirms the value, saved as new evidence, which clears the flag.
- **It changed:** a new value, saved as a REPLACE, which may in turn flag its own dependents.
- **Review later:** an append-only deferral note; the memory stays flagged.

### Dependency-aware Ask

**Ask about dependencies** recognises eight question types by their wording: what a subject depends on,
what depends on it, the full chain, what a change would affect, indirect dependents, why revalidation is
needed, current links, and removed or edited links. Standard **Ask** handles current, as-of, history,
known-at, "ever" and review-list questions. Answers are written by **SQL and fixed templates with `[M#]`
citations**. This is **structured retrieval, not RAG**, and no model writes the answer.

### Also included

- **Memory Impact Preview:** the real engine runs on an in-memory copy, and stale previews are refused.
- **Memory graph:** entities, values, history arrows, dependency arrows and revalidation markers, with
  filters by subject, dependency chain and environment.
- **Dark and light themes** in the MemoryMesh navy, cyan and purple identity, using Streamlit's own theme
  only (no custom CSS, HTML or JavaScript).

## How MemoryMesh works

```mermaid
flowchart LR
    UI["Streamlit pages<br/>app.py · app_pages/ · ui/"]
    PV["preview.py<br/>disposable copy"]
    EX["extractor.py<br/>rules or optional Gemini"]
    EN["engine.decide()<br/>five-decision rules"]
    ME["memory.py<br/>one transaction"]
    DB[("SQLite<br/>memories · sources · evidence<br/>decisions · history")]
    RV["Still true / It changed<br/>Review later / Manage links"]
    DI["dependency_impact.py<br/>read-only traversal"]
    AN["retrieval.py ·<br/>dependency_answers.py"]
    CO["confidence.py ·<br/>graph.py"]
    UI -->|note or link| PV --> EX --> EN --> ME --> DB
    UI -->|revalidation| RV --> EN
    RV -->|deferral or link ending| DB
    DB -.-> DI
    DB -.-> AN
    DI -.-> CO
    DI -.-> AN
    AN -.->|answers with citations| UI
    CO -.->|labels and graph| UI
```

Solid arrows write; dotted arrows only read. Every write runs in one SQLite transaction under the app's
write lock. The full design, including the decision rules, the database tables, schema versions and the
dependency traversal, is in **[docs/ARCHITECTURE.md](docs/ARCHITECTURE.md)**.

## Screenshots

No application screenshots are included in the repository yet. The brand identity used by the app is
shown in the brand sheet:

![MemoryMesh brand sheet](assets/branding/previews/memorymesh-brand-sheet.png)

## Quick start (Windows PowerShell)

**Prerequisites:** Python 3.12 (development and testing used 3.12; `check_setup.py` accepts 3.10 or
newer, untested). No API key, GPU or internet connection is needed in rules-only mode.

> **Which databases the app uses.** With the default settings the app opens `data/memorymesh.db` (*My
> memory*), `data/memorymesh_demo.db` (*Demo sandbox*) and `data/dependency_workspace.db` (*Dependency
> intelligence*), and creates any that do not exist; `check_setup.py` also creates `data/memorymesh.db`.
> To rehearse or demonstrate without touching files you want to keep, first point all three settings at
> new files, as in the demo guide's
> [fresh-session setup](docs/DEMO_GUIDE.md#22-prepare-a-fresh-isolated-session-powershell).

From the project folder (the one that contains `app.py`):

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
Copy-Item .env.example .env        # optional settings; add a Gemini API key only if you want AI extraction
python scripts\check_setup.py      # checks packages and settings
streamlit run app.py
```

- If `Activate.ps1` is blocked, run `Set-ExecutionPolicy -Scope CurrentUser RemoteSigned` once.
- `check_setup.py` creates your memory database, with empty tables, if it does not exist yet.
- Open the address Streamlit prints (normally `http://localhost:8501`). Stop the app with **Ctrl+C**.

### Configuration

Settings are read from `.env` in the project folder, or from environment variables. `.env` is listed in
`.gitignore`; never commit it.

| Setting | Default | Meaning |
| --- | --- | --- |
| `GEMINI_API_KEY` | *(empty)* | Optional Gemini API key; without it, no AI is used |
| `GEMINI_MODEL` | `gemini-3.5-flash-lite` | Gemini model name |
| `EXTRACTION_MODE` | `auto` | `auto` (Gemini, falling back to rules), `llm` (Gemini only) or `rules` (no AI) |
| `MEMORYMESH_DB` | `data/memorymesh.db` | Your memory database |
| `MEMORYMESH_DEMO_DB` | `data/memorymesh_demo.db` | The separate demo sandbox |
| `MEMORYMESH_DEPENDENCY_DB` | `data/dependency_workspace.db` | The Dependency workspace's database |

Relative paths start from the project folder.

### Rules-only mode

Leave `GEMINI_API_KEY` empty or set `EXTRACTION_MODE=rules`. Then nothing leaves the computer:
extraction uses the rule-based extractor, decisions always use the rules (in every mode), and answers come
from fixed templates. The rule-based extractor reads simple sentences about Python version, Node.js
version, database host, diet, deadline, owner and simple events.

## Workspaces

Choose the workspace under **Workspace** in the sidebar.

| Workspace | Pages | Database |
| --- | --- | --- |
| **Standard memory** | Home · Add something to remember · Your archive · How things changed · Connections · Things to review · See what will change · Ask about what you remember · Settings & privacy | **My memory** or **Demo sandbox**, chosen under **Showing** |
| **Dependency intelligence** | Dependency overview · Add or link subjects · Dependency graph · Manage dependencies · Impact & revalidation · Things to review · Ask about dependencies · Settings & privacy | Its own file (`MEMORYMESH_DEPENDENCY_DB`) |

**Database separation** (`memorymesh/workspaces.py`):

- The three databases must be different files.
- The Dependency workspace refuses the four protected files (`data/memorymesh.db`,
  `data/memorymesh_demo.db`, `data/dependency_demo.db`, `data/dependency_demo_sandbox.db`) and files
  created by `scripts\dependency_demo.py`.
- *Load demo scenario* and `scripts\run_demo.py` wipe and rebuild **only the demo sandbox**.
- The Dependency workspace has no reset control; start again with a new file.
- New databases are created at schema version 1. *Review later* needs version 1, and older databases can be
  migrated **as a copy** with `scripts\migrate.py copy <source> <new file>`.

## Five-minute demo

Before you start, set up a fresh session with new database files, as in
[DEMO_GUIDE.md, section 2.2](docs/DEMO_GUIDE.md#22-prepare-a-fresh-isolated-session-powershell). Do not
use existing database files that you want to keep. **Load demo scenario wipes and rebuilds the configured
demo sandbox database** (by default `data/memorymesh_demo.db`), and so does `scripts\run_demo.py`;
neither touches *My memory*.

1. **Standard memory → Demo sandbox → Data controls → Load demo scenario.** This replays 13 scripted
   events producing all five decisions (also `python scripts\run_demo.py`).
2. **Ask** "What Python version does Server A use?": production 3.12 from two sources, staging 3.10, and
   an uncertain claim kept apart for review.
3. **Ask** "What Python version did Server A use in production on 2025-12-01?": 3.10, from the history.
4. **Workspace → Dependency intelligence → Load guided example** (into an empty workspace). Server Orion
   moved to Python 3.12, so App Nimbus is flagged directly and App Ledger through App Nimbus (two hops).
   App Atlas, linked in staging only, is not flagged.
5. **Impact & revalidation:** resolve flags with *It changed*, *Review later* and *Still true*; then
   **Ask about dependencies** "Show the full dependency chain for App Ledger."

The full presenter script, with exact inputs, expected results, a 3-minute version, safe rehearsal setup
and troubleshooting, is in **[docs/DEMO_GUIDE.md](docs/DEMO_GUIDE.md)**. A terminal version of the
dependency story is `python scripts\dependency_demo.py`. It runs in memory only; `--save`, `--serve` and
`--cleanup` manage two marked files of its own.

## Testing and evaluation

These are three different kinds of evidence:

| Kind | Result | What it shows |
| --- | --- | --- |
| **Automated tests** (`python -m pytest`) | **2,027 passed, 3 skipped, 0 failed** — full regression on **8 December 2026**, Python 3.12, Windows 11, AI disabled. | The code behaves as specified: decisions, dates, review safety, extraction, retrieval, support labels, dependency impact, revalidation, workspaces and database isolation, every page of the app (Streamlit `AppTest`), and theme contrast. The 3 skips need symbolic-link permission that Windows did not grant. Tests use in-memory or temporary databases only, with every AI call mocked |
| **Evaluation** | **24/24** hand-written decision cases, recorded on **2 December 2026** ([results](docs/evaluation_results_rules.md)). The [evaluation dataset](data/evaluation/README.md) has 12 scenarios, 48 steps and 29 questions; an earlier version of this README reported 12/12, 48/48 and 29/29 from `data\evaluation\validate.py`, but **no result file is kept and it was not re-run** for this documentation | The rules give the expected decisions and answers on curated cases. This is not a real-world accuracy benchmark |
| **Benchmark** (`python scripts\benchmark.py`) | **Historical:** measured on **5 December 2026** against commit `861f0bc` with uncommitted changes, before later implementation and interface changes, and not re-run since ([BENCHMARKS.md](docs/BENCHMARKS.md), [raw results](benchmarks/results/)). Offline, in-process, rules-only timings at 100 and 1,000 notes on one laptop; for example, at 1,000 notes, `ingest()` median 1.5 ms and dependency impact 9.9 ms | Indicative speed of the pipeline as it was then; not a benchmark of the current code. Not measured at larger scale, through the browser, or with Gemini |

`python data\evaluation\validate.py` replays the evaluation dataset in memory. `scripts\evaluate.py`
regenerates the evaluation results file and overwrites it.

## Technology stack

Python 3.12 · Streamlit 1.68 (interface, navigation, themes and the built-in Graphviz chart) · SQLite
(`sqlite3`) · NetworkX (graph) · pandas and Altair (tables and charts) · requests and python-dotenv
(optional Gemini REST API and settings) · pytest.

| AI-track question | Answer |
| --- | --- |
| Model required | **None.** Rules-only mode uses no model |
| Optional model | Google Gemini via REST (no SDK, temperature 0, cached), for fact extraction and an optional one-sentence answer introduction only. **The live Gemini integration has not been verified**; every AI path is tested with mocked replies |
| Training or fine-tuning | None |
| Embeddings, vector database, RAG, agents | **None.** Relational SQLite, rule-based question parsing, SQL and fixed templates |
| Tokens and hardware | Rules-only: 0 provider tokens, CPU only. Gemini token use and latency: not measured |

## Honest capability summary

MemoryMesh is a working, **rules-first, conflict-aware and dependency-driven memory system** with
structured temporal history, provenance, explainable decisions and human revalidation. It is **not** a
fully autonomous, general-purpose AI memory platform:

- it reads simple, structured sentences and recognised question patterns, not arbitrary natural language;
- support labels are qualitative, not calibrated probabilities;
- source trust is assigned by hand, not learned;
- the temporal model is not fully bi-temporal;
- only four dependency attributes are supported, entered with a form;
- it is a local, single-user Streamlit and SQLite application, not a demonstrated production, multi-user
  or distributed deployment;
- live Gemini integration has not been verified.

Every limitation, known interface issue and possible future improvement is listed in
**[docs/LIMITATIONS.md](docs/LIMITATIONS.md)**.

## Documentation

| Document | Contents |
| --- | --- |
| [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) | System design, decision rules, temporal model, provenance, dependency traversal, revalidation, retrieval, databases and schema, modules |
| [docs/DEMO_GUIDE.md](docs/DEMO_GUIDE.md) | Step-by-step judge demonstration (about 9 and 3 minutes), safe setup and troubleshooting |
| [docs/LIMITATIONS.md](docs/LIMITATIONS.md) | Functional, interface and operational limitations, safety boundaries and future work |
| [docs/evaluation_results_rules.md](docs/evaluation_results_rules.md) | Generated results of the 24 evaluation cases |
| [data/evaluation/README.md](data/evaluation/README.md) | The 12-scenario evaluation dataset and its validator |

## Project structure

```
memorymesh/                    project folder
├── app.py                     Streamlit entry point: sidebar, workspaces and navigation
├── app_pages/                 the pages of both workspaces (12 files)
├── ui/                        shared interface code (state and write lock, navigation, forms, graph, theme)
├── memorymesh/                the engine (no Streamlit): extraction, decision engine, memory, retrieval,
│                              support labels, dependency impact, revalidation, workspaces, schema
├── assets/branding/           logos, icons, illustrations (SVG) and the brand sheet
├── .streamlit/config.toml     Dark and Light themes
├── demo/                      scripted demo events and questions, dependency questions, evaluation cases
├── data/                      database files (git-ignored) and the evaluation dataset (data/evaluation/)
├── scripts/                   check_setup, run_demo, dependency_demo, evaluate, migrate, benchmark
├── docs/                      architecture, demo guide, limitations, evaluation results
├── benchmarks/results/        saved benchmark runs
├── tests/                     pytest suite (isolated in-memory and temporary databases)
├── requirements.txt
└── .env.example               settings template (copy to .env)
```
