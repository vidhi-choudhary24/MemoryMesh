# MemoryMesh architecture

How MemoryMesh works inside: what each part does, how a piece of information becomes memory, how
changes travel along dependencies, and where the boundaries are. For installation and the feature tour
see the [README](../README.md); for a step-by-step presentation see the
[demonstration guide](DEMO_GUIDE.md).

Every statement here describes the current code. File names are given so that each claim can be checked.

Contents

1. [System overview](#1-system-overview)
2. [Architecture diagram](#2-architecture-diagram)
3. [Conflict-resolution engine](#3-conflict-resolution-engine)
4. [Temporal memory](#4-temporal-memory)
5. [Provenance and support labels](#5-provenance-and-support-labels)
6. [Dependency intelligence](#6-dependency-intelligence)
7. [Revalidation architecture](#7-revalidation-architecture)
8. [Retrieval and Ask](#8-retrieval-and-ask)
9. [Database and workspace architecture](#9-database-and-workspace-architecture)
10. [Application architecture](#10-application-architecture)
11. [Execution modes and external services](#11-execution-modes-and-external-services)
12. [Technical limitations](#12-technical-limitations)
13. [Reference: pages, preview, attributes and the graph](#13-reference-pages-preview-attributes-and-the-graph)
14. [Testing and test isolation](#14-testing-and-test-isolation)

---

## 1. System overview

MemoryMesh is a deterministic, **rules-first** memory engine with a Streamlit interface and a SQLite
store. A typical AI memory stores text, retrieves the closest match and generates an answer. MemoryMesh
instead decides, before saving, what each new piece of information means for what it already knows. It
keeps every past value, and it reports which other facts a change may have made out of date.

| Concern | What it does | Where |
| --- | --- | --- |
| **Memory storage** | Facts are rows of *entity · attribute · environment = value*, each with a status (`active`, `historical`, `corrected`, `pending_review`, `rejected`) and a validity period | `memorymesh/db.py` (`memories`) |
| **Capture and normalization** | Text becomes structured claims (rule-based extractor, optional Gemini, or a structured form). Each claim is checked against the original text, and names, environments and values are normalized | `extractor.py`, `normalize.py`, `signals.py`, `dependency_form.py` |
| **Conflict detection** | Each claim is compared with what is stored for the same entity, attribute and environment, including the history | `engine.py` |
| **Decision resolution** | A fixed, ordered rule list gives exactly one of five decisions (REPLACE, MODIFY, COEXIST, REJECT, REVIEW) with a sub-type and a written reason | `engine.decide()` |
| **Persistence** | The decision is applied in one transaction: new rows, status changes, validity dates, evidence, the decision and history rows | `memory.apply_decision()`, `memory.ingest()` |
| **Temporal history** | Validity periods (`valid_from`, `valid_to`) and belief periods (`recorded_at`, `superseded_at`); old values are closed, never deleted | `engine.py`, `memory.py`, `retrieval.py` |
| **Provenance** | Every memory links to its sources, observations, evidence, decisions and change history | `evidence.py` |
| **Dependency intelligence** | Dependency links are ordinary memories. Upstream changes are traced along them, multi-hop, to flag dependent memories for revalidation. This is read-only | `dependency_impact.py` |
| **Revalidation** | A person resolves a flag: *Still true*, *It changed* or *Review later*. Links can be edited or removed | `revalidation.py`, `it_changed.py`, `review_later.py`, `dependency_manage.py` |
| **Retrieval and explanation** | Questions are parsed by rules and answered by SQL from fixed templates with `[M#]` citations; support labels explain each answer | `retrieval.py`, `dependency_answers.py`, `confidence.py` |
| **User interface** | Two workspaces of Streamlit pages; the interface presents data and calls the functions above, and never writes SQL itself | `app.py`, `app_pages/`, `ui/` |

Three principles run through the design:

1. **Decisions are rules, not AI.** The AI, if enabled, only reads text into claims, and those claims are
   checked against the text by plain Python.
2. **Nothing is overwritten without history.** Values change status and get end dates; every change is in
   `memory_history`. Data is deleted only by an explicit **Reset memory** or a demo replay, which wipes the
   demo database only.
3. **Explanations are computed, not stored.** Revalidation flags, support labels and the graph are worked
   out again from the records whenever they are shown.

---

## 2. Architecture diagram

Solid arrows are **write paths**; dotted arrows are **read paths**.

```mermaid
flowchart TB
    subgraph IN["Input (Streamlit pages)"]
        NOTE["Write a note<br/>(Add page)"]
        LINK["Link two subjects<br/>(structured form)"]
        REVAL["Still true / It changed<br/>(Impact & revalidation)"]
        DEFER["Review later"]
        MANAGE["Edit / Remove link<br/>(Manage dependencies)"]
        REVIEWUI["Things to review<br/>(human decision)"]
        LOAD["Load guided example<br/>(empty workspace only)"]
        Q["Question<br/>(Ask pages)"]
    end

    subgraph CAP["Capture and normalization"]
        PREV["preview.py<br/>run on a disposable<br/>in-memory copy"]
        EXT["extractor.py<br/>rules or optional Gemini"]
        FIN["finalize_claim()<br/>check claim against text"]
    end

    ENG["engine.decide()<br/>ordered rules,<br/>five decisions"]
    APPLY["memory.py<br/>apply_decision() · resolve_review()<br/>one transaction"]

    subgraph DB["SQLite (one database per store)"]
        MEM[("memories<br/>(facts and dependency links)")]
        PROV[("sources · observations · evidence<br/>decisions · memory_history")]
        RD[("review_deferrals<br/>(schema v1, append-only)")]
    end

    subgraph READ["Read-only analysis (never stored)"]
        IMP["dependency_impact.py<br/>upstream changes, multi-hop<br/>traversal, revalidation reasons"]
        CONF["confidence.py<br/>support labels"]
        GRAPH["graph.py<br/>memory graph"]
        RET["retrieval.py<br/>standard questions"]
        DANS["dependency_answers.py<br/>dependency questions"]
    end

    NOTE --> PREV
    PREV -- "Confirm and save<br/>(refused if stale)" --> EXT
    LINK -- "claim built by dependency_form.check()" --> PREV
    EXT --> FIN --> ENG --> APPLY
    REVAL -- "sentence through ingest();<br/>must be MODIFY/reinforce<br/>or REPLACE/supersede" --> ENG
    MANAGE -- "edit: new link through ingest()<br/>(must be COEXIST)" --> ENG
    MANAGE -- "end the old link: direct update<br/>in dependency_manage.py" --> MEM
    MANAGE -- "observation, human decision,<br/>two history rows" --> PROV
    REVIEWUI -- "memory.resolve_review()" --> APPLY
    APPLY --> MEM
    APPLY --> PROV
    DEFER --> RD
    LOAD -- "copy of rows built and checked<br/>in a private in-memory database" --> MEM
    LOAD -- "their evidence, decisions<br/>and history" --> PROV

    MEM -.-> IMP
    PROV -.-> IMP
    RD -.->|"is a deferral still active?"| REVAL
    IMP -.-> CONF
    IMP -.-> GRAPH
    IMP -.-> DANS
    MEM -.-> RET
    PROV -.-> CONF
    Q -.-> RET
    Q -.-> DANS
    RET -.->|"answer + [M#] citations"| OUT["Answer, evidence panel,<br/>support labels, graph,<br/>revalidation cards"]
    DANS -.-> OUT
    CONF -.-> OUT
    GRAPH -.-> OUT
```

Notes on the diagram:

- **Preview before saving.** A note or link is first run through the full pipeline on an in-memory copy
  of the database (`preview.py`), so the person sees every consequence before anything is written. The
  real save repeats the same pipeline and is refused if the database changed since the preview (a state
  token, `preview.state_token()`).
- **Revalidation writes go through the same engine.** *Still true* and *It changed* turn the person's
  input into an ordinary sentence and run it through `ingest()` and `engine.decide()`. They are accepted
  only if the engine gives the one expected outcome.
- **Writes that are not an `engine.decide()` outcome.** Each still runs in one transaction:
  - **Review later** writes one row to `review_deferrals` and touches no memory, evidence, decision or
    history row.
  - **Ending a link** (Remove, and the old link of an Edit) is a direct update in `dependency_manage.py`:
    the link becomes `historical` with `valid_to` and `superseded_at` set, and an observation from the
    named source, a human decision (MODIFY · `dependency_removed` or `dependency_edited`) and two history
    rows are written with it. It does not go through `memory.apply_decision()`. The new link of an Edit
    does go through `ingest()` and the engine.
  - **Things to review** applies the person's choice with `memory.resolve_review()`: a human decision, not
    an engine decision.
  - **Load guided example** (`dependency_scenario.load()`) copies rows into an empty, unprotected
    workspace file. The rows themselves were produced by the normal pipeline (`ingest()` and the engine)
    in a private in-memory database and checked there first.
  - **Reset memory** and the Standard demo replay delete the rows of one database (the replay then adds
    its events again through `ingest()` and the engine). They are not shown in the diagram.
- **Dependency analysis is never stored.** `dependency_impact` reads the tables each time a view needs
  it. Its report feeds the support labels, the graph, the dependency answers and the revalidation pages.

---

## 3. Conflict-resolution engine

`memorymesh/engine.py` answers one question: *a new claim has arrived; what should happen to memory?*
It is pure Python with no AI and no database access: the caller passes in the claim and the relevant
stored rows. The same input always gives the same decision. The rules are checked **in order, and the
first rule that matches decides**.

### The five outcomes

| Decision | Sub-types | Effect on stored memory |
| --- | --- | --- |
| **REPLACE** | `supersede`, `correction` | The new value becomes `active`. The old value is closed (`valid_to` = the new start) and becomes `historical`, or `corrected` after an explicit correction |
| **MODIFY** | `reinforce`, `refine`, `date_correction` (also `dependency_removed`, `dependency_edited` and reviewer endings, made by people) | The existing memory is kept and given more evidence, a more specific value (3.12 → 3.12.4) or a corrected start date |
| **COEXIST** | `new_fact`, `different_scope`, `different_entity`, `multi_value`, `event`, `historical`, `historical_split` | The new value is stored beside the existing ones. A backdated fact is fitted into the history without overlapping periods |
| **REJECT** | `policy`, `low_credibility` | The incoming claim is stored as `rejected` with its reason; memory is unchanged |
| **REVIEW** | `entity_unclear`, `incomplete`, `negated`, `unverified_new`, `uncertain`, `scope_unclear`, `conflict` | The claim is stored as `pending_review` and waits for a person on **Things to review** (`memory.resolve_review()`) |

### Decision flow

```mermaid
flowchart TD
    C["Claim (checked against its text)"] --> R1{"Text gives orders?"}
    R1 -- yes --> REJP["REJECT · policy"]
    R1 -- no --> R2{"Entity unclear?"}
    R2 -- yes --> REVE["REVIEW · entity_unclear"]
    R2 -- no --> R3{"No value, or the text<br/>says it is NOT true?"}
    R3 -- yes --> REVN["REVIEW · incomplete / negated"]
    R3 -- no --> R4{"One-off event?"}
    R4 -- yes --> COEV["COEXIST · event"]
    R4 -- no --> R5{"Source unverified?"}
    R5 -- "same value" --> MODR1["MODIFY · reinforce"]
    R5 -- "contradicts" --> REJL["REJECT · low_credibility"]
    R5 -- "nothing to compare" --> REVU1["REVIEW · unverified_new"]
    R5 -- no --> R6{"Writer unsure?"}
    R6 -- yes --> REVU["REVIEW · uncertain"]
    R6 -- no --> R7{"Environment does<br/>not line up?"}
    R7 -- yes --> REVS["REVIEW · scope_unclear"]
    R7 -- no --> R8{"Anything stored for this<br/>entity + attribute + environment?"}
    R8 -- no --> CON["COEXIST · new_fact /<br/>different_scope / different_entity"]
    R8 -- yes --> R9{"Compare with stored value<br/>and its history"}
    R9 -- "same value" --> MODR["MODIFY · reinforce<br/>(or date_correction)"]
    R9 -- "more specific" --> MODF["MODIFY · refine"]
    R9 -- "multi-valued attribute" --> COM["COEXIST · multi_value"]
    R9 -- "explicit correction" --> REPC["REPLACE · correction"]
    R9 -- "change word or<br/>explicit later date" --> REPS["REPLACE · supersede"]
    R9 -- "fits a past period" --> COH["COEXIST · historical /<br/>historical_split"]
    R9 -- "different value,<br/>no sign of change" --> REVC["REVIEW · conflict"]
```

This diagram simplifies rule 9. The full ordered list, including the date-dependent cases that send a
claim to REVIEW `conflict` (for example a correction dated inside a past period), is the docstring at the
top of `memorymesh/engine.py`.

### Safeguards

- **A different value is never enough on its own to replace a memory.** REPLACE needs a change word
  ("migrated", "is now", …) or an explicit date found in the original text by `signals.py`, or an
  explicit correction. This holds even when the claim came from the AI.
- **Signals come from the text, not the model.** `extractor.finalize_claim()` keeps a date only if it is
  written in the text, and decides the claim type (update, correction, uncertain, negated) from words
  actually present.
- **Contradictions are never resolved by guessing.** A conflicting value without a sign of change goes to
  REVIEW; an unverified source contradicting memory is rejected.
- **Reviewer choices are checked.** `memory.resolve_review()` refuses a choice that would break the
  timeline, activate a "no longer true" claim, or replace a value in a different environment.

### How history is preserved

No decision deletes a memory. Replaced values keep their row with a closed validity period and a new
status. Every status or date change is written to `memory_history`, and every decision to `decisions`
with its type, sub-type, reason and maker (rules or human). REJECT and REVIEW also keep the incoming
claim as a row (`rejected` or `pending_review`), so a refused claim remains evidence that it was received.

---

## 4. Temporal memory

### Columns

| Column (`memories`) | Meaning |
| --- | --- |
| `valid_from` | When the fact became true in the world |
| `valid_from_approx` | 1 if `valid_from` is an estimate (the day the text was received), 0 if a date was written in the text |
| `valid_to` | When it stopped being true (`NULL` = still true) |
| `recorded_at` | When MemoryMesh learned it |
| `superseded_at` | When MemoryMesh stopped believing it |

Valid periods include the start and exclude the end: a value is true on a day if
`valid_from <= day < valid_to`.

### Rules

- **Dates in the text win.** "On 2026-06-01 …", "1 June 2026", "June 1, 2026", "today" and "yesterday"
  set the start of the fact.
- **Estimates are marked.** With no date in the text, the day received is used as an estimated start
  (shown with `~` or "approx."). An estimate means "known to be true by then"; it never decides which of
  two facts came first.
- **No overlaps.** For one entity, attribute and environment, periods never overlap and never run
  backwards. Backdated facts are fitted in (`COEXIST · historical` / `historical_split`); when that cannot
  be done safely the claim goes to REVIEW.
- **Same-day replacement** is kept as history and shown as "(replaced the same day)"; the newer value
  answers for that day.

### Current, historical, as-of and known-at

`retrieval.py` recognises six standard intents: `current`, `as_of`, `history`, `known_at`, `ever` and
`review`.

| Question type | What it reads |
| --- | --- |
| **Current** | `active` memories |
| **As of a date** ("…on 2025-12-01?") | Memories whose **valid** period contains the date: what was true in the world then |
| **History** | Every value of the entity and attribute, with periods and corrections |
| **Known at a date** ("What did MemoryMesh know … on 2026-06-02?") | What MemoryMesh **believed** at the end of that day: `recorded_at` (or the moment a reviewer accepted it) ≤ that moment < `superseded_at`. Rows stored directly as past periods are excluded, because they were never believed current |
| **Ever** | Whether a value was ever accepted, including rejected claims and why |

### Temporal limitations

- **Not fully bi-temporal.** MemoryMesh keeps a valid period and a belief period per row, but it is not
  a complete valid-time/transaction-time model. The belief period is derived from `recorded_at`,
  `superseded_at` and review history, not from an independent transaction-time table, and corrections
  rewrite the start date of the existing row (recorded in `memory_history`).
- **Day granularity** for validity; times are kept only for recording and belief moments.
- **Estimated starts** limit ordering: two facts with only estimated dates are not ordered by them.

---

## 5. Provenance and support labels

### Records

| Table | Role |
| --- | --- |
| `sources` | Who said something, with a **trust level** (`verified`, `normal` or `unverified`) set by the person the first time the source is used. It is never learned or changed automatically |
| `observations` | Every piece of text received, when, from which source, and how it was extracted (AI, rules, saved demo claims, or a structured form) |
| `evidence` | Which observations support which memory; a second source restating a value adds evidence (MODIFY · reinforce) |
| `decisions` | Every decision: type, sub-type, reason, and whether rules or a person made it |
| `memory_history` | Every change to a memory's status, dates or value |

`evidence.evidence_for()` assembles all of this for one memory. It is shown in the **Evidence** panel on
Ask and on Your archive.

### Support labels

`confidence.py` gives each **active** memory one of three qualitative labels, by fixed rules over these
records:

| Label | Rule |
| --- | --- |
| **Needs attention** | A claim waiting for review refers to the memory, **or** it needs revalidation (section 7). Takes precedence |
| **Well supported** | A reviewer confirmed it, **or** at least two distinct sources that are not `unverified` support it, at least one `verified` |
| **Supported** | Any other active memory |

Each label is shown with its reasons: how the note was read, the trust level of each source, the count of
distinct sources, any reviewer confirmation, and every open problem by name.

> **Support labels are not probabilities and are not calibrated.** No number is computed, the AI is
> never asked for one, and the decision engine never reads the labels: they explain memory; they do not
> change it. Source reliability is whatever trust level the person assigned.

---

## 6. Dependency intelligence

### Representation

A dependency is an **ordinary memory** whose value is the name of another entity, its *upstream*:

```
App Nimbus · depends_on_python_version = Server Orion      (environment: general)
```

There is no separate links table: a link has the same status, validity, evidence, decisions and history
as any fact. The four supported attributes are defined in `normalize.DEPENDENCY_ATTRIBUTES`:

| Attribute | Watches the upstream's |
| --- | --- |
| `depends_on_python_version` | `python_version` |
| `depends_on_nodejs_version` | `nodejs_version` |
| `depends_on_database_host` | `database_host` |
| `depends_on_os_version` | `os_version` |

Links are entered only through **Link two subjects** (`dependency_form.check()`). That builds one
structured claim, which is previewed and saved through the normal `ingest()` and `engine.decide()`. The
upstream must be a subject memory already knows. Text extraction (rules or AI) refuses dependency claims.

### Building the graph of links

`dependency_impact.dependency_edges()` turns every **active** dependency memory with a known upstream
into an edge. Self-dependencies and unknown upstreams are reported as *ignored*. Historical, corrected,
rejected and pending links create no edge.

### Upstream changes

`dependency_impact.upstream_changes()` reads `memory_history` for memories that stopped being current:
superseded, refined, corrected, or ended by a reviewer. A date correction is not a change of value and
flags nothing.

### Traversal, environments and loop safety

For each change, `_traverse()` runs a **breadth-first search** downstream:

- **Attribute-specific:** only edges that watch the changed attribute are followed, at every hop. A
  database-host change never follows a Python-version link.
- **Environment-compatible:** two environments are compatible when equal or when either is `general`. An
  edge is followed only if compatible with the environment being carried. A `general` edge carries the
  change's environment onward; a scoped edge carries its own. A downstream memory is flagged only if its
  environment is compatible with the one carried.
- **Loop-safe:** a visited set starts with the changed entity. Each entity is reached at most once, by the
  shortest path, and the entity that changed is never flagged by its own change.
- **What is flagged:** every active memory of a reached entity, except its own dependency links and
  one-off events, **if the change happened after the memory was last confirmed**. Last confirmed means
  its recording, its newest evidence from a source that is not `unverified`, or a reviewer's acceptance.

The same traversal answers hypothetical questions ("What would be affected if…?") through
`reach_if_changed()`, which stores nothing.

```mermaid
flowchart TD
    CH["Upstream change in memory_history<br/>(superseded / refined / corrected / ended)"] --> BFS["Breadth-first traversal<br/>visited = {changed entity}"]
    BFS --> E{"Next edge watches the<br/>changed attribute and its<br/>environment is compatible?"}
    E -- no --> SKIP["Not followed"]
    E -- yes --> V{"Downstream entity<br/>already visited?"}
    V -- yes --> STOP["Stop (cycle or longer path)"]
    V -- no --> F["For each active memory of that entity<br/>(not its links, not events)<br/>with a compatible environment"]
    F --> T{"Change after the memory<br/>was last confirmed?"}
    T -- no --> OK["Not flagged"]
    T -- yes --> FLAG["Flagged: reason with change,<br/>path, link ids, hop count"]
    FLAG --> UI["Needs attention label · graph marker ·<br/>Impact & revalidation card · Ask"]
    UI --> P{"Person decides"}
    P -- "Still true" --> ST["MODIFY · reinforce<br/>new evidence → flag clears"]
    P -- "It changed" --> IC["REPLACE · supersede<br/>old value historical; this<br/>is a new upstream change"]
    P -- "Review later" --> RL["review_deferrals row<br/>flag stays"]
    IC -.-> CH
```

### Editing and removing links

`dependency_manage.py` lists every link with its state and problems (for example an unknown upstream),
and plans an edit or removal with a preview of every memory whose revalidation state would change.

- **Remove:** the link is ended as a human decision (MODIFY · `dependency_removed`). It becomes
  historical with history rows, and who removed it and why are recorded as an observation from a named
  source. Nothing is deleted.
- **Edit** (another upstream, attribute or environment): the new link is saved through the normal
  pipeline (the engine must answer COEXIST), and the old one is ended (MODIFY · `dependency_edited`) in
  the **same transaction**. The dependent subject cannot be changed; remove the link and add another.
- A link's own change flags nothing. What changes is which memories the remaining links reach.
- Past links stay queryable: "Which dependency links were removed or edited?"

---

## 7. Revalidation architecture

### How revalidation is calculated

**No flag is stored.** Whether a memory needs revalidation is recalculated from `memories`,
`memory_history`, `evidence` and `decisions` each time a page or answer needs it
(`dependency_impact.revalidation_reasons()`). Resolving a flag therefore means **adding a record** that
changes the calculation, never editing a flag.

### The three actions

| Action | Module | What is written | Effect on the flag |
| --- | --- | --- | --- |
| **Still true** | `revalidation.py`, `ui/still_true.py` | A restatement of the current value, saved through `ingest()`. It is accepted only if the engine answers **MODIFY · reinforce** on exactly that memory, giving an observation, evidence, the decision and a `reinforced` history row | New confirming evidence after the change clears that memory's flag |
| **It changed** | `it_changed.py`, `ui/it_changed.py` | A new value, saved through `ingest()`. It is accepted only if the engine answers **REPLACE · supersede** on exactly that memory; the old value becomes historical | The flagged value is no longer current. The change is itself an upstream change, so its own dependents are flagged |
| **Review later** | `review_later.py`, `ui/review_later.py` | One `deferred` row in `review_deferrals` (optional reason and review-after date, today or later). **Review now** writes a `reopened` row | None: the memory stays flagged and keeps *Needs attention*. A deferral stops applying when the flags it covered change (a fingerprint of the flag structure) |

**It changed** is also offered as **Report a change** for any current value, including upstream values
that are never flagged themselves.

### Source rules

- **Still true:** an existing source keeps its stored trust; `unverified` is refused. A new source must be
  given `verified` or `normal`. The explanation must plainly say the value was checked: uncertain,
  negative, change or instruction wording is refused.
- **It changed:** there is no trust choice. An existing source keeps its trust (`unverified` is refused),
  and a new source is recorded as `normal`. The new value must differ from the current one, and must not
  be just a more specific form of it. The date is optional, never in the future, and after the current
  value's start.

### Write safety

Every revalidation and link-management save follows the same pattern:

1. **Check and forecast, writing nothing.** Inputs are validated. The outcome is previewed, and for It
   changed and link edits the impact is forecast on a disposable in-memory copy.
2. **Save under two locks.** In-process, the app's re-entrant `WRITE_LOCK` (`ui/state.py`) is held for
   the whole operation, on a dedicated connection (`state.write_connection()`). In SQLite, `BEGIN
   IMMEDIATE` reserves the database against every other connection and process.
3. **Re-check under the lock.** The memory must still be in the state that was checked; a check made
   stale by another save is refused. The engine's outcome is verified before `COMMIT`; anything else is
   rolled back, so either the whole change is saved or nothing is.
4. **Save once.** Repeated or overlapping clicks save once. Success is reported only after the commit.

---

## 8. Retrieval and Ask

### Standard retrieval

`retrieval.ask()` → `understand_question()` extracts, by rules, the **entity**, **attribute**,
**environment**, **date** and **intent** (one of the six in section 4). A status-aware SQL query then reads
the matching rows, and `build_answer()` writes the answer from a **fixed template**.

- Values, dates and citations come straight from the rows, so they always match the database. `[M3]`
  means memory 3.
- An unknown entity gets "I have no memory about … I won't guess" rather than an answer about another
  entity.
- Unresolved claims are listed separately as *waiting for review, not counted as true*.
- Each cited memory can be opened in the Evidence panel with its support label.

### Dependency-aware questions

Questions with dependency wording ("depends on", "dependency chain", "what would be affected",
"revalidation", …) are routed to `dependency_answers.py`, which has eight intents:

| Intent | Example |
| --- | --- |
| What a subject depends on | "What does App Nimbus depend on?" |
| What depends on it | "Which applications depend on Server Orion?" |
| Whole chain | "Show the full dependency chain for App Ledger." |
| What a change would reach | "What would be affected if Server Orion's Python version changed?" |
| Only the indirect part | "Which memories depend indirectly on Server Orion's Python version?" |
| Why revalidation is needed | "Why does App Nimbus need revalidation?" |
| Current links | "Which dependencies are currently active?" |
| Removed and edited links | "Which dependency links were removed or edited?" |

They use the same edges, environment rule and traversal as section 6, and the same `[M#]` citations. Only
current links are followed; ignored and pending links are listed apart, and past links appear only when
asked for. A regression test compares 45 standard questions with answers recorded before dependency
routing existed.

### Limitations

- **Structured retrieval, not RAG.** No model reads retrieved memories or writes an answer. The optional
  AI introduction (section 11) is sent only the question, and its output is checked so that it cannot
  change the answer.
- **Fixed question patterns.** Questions are recognised by wording. Other phrasings may not be understood,
  and MemoryMesh does not reason over arbitrary questions.
- **No embeddings and no vector search.** Lookup is by entity, attribute, environment, status and date.

---

## 9. Database and workspace architecture

### Workspaces and databases

| Workspace | Store | Setting | Default file |
| --- | --- | --- | --- |
| Standard memory | My memory | `MEMORYMESH_DB` | `data/memorymesh.db` |
| Standard memory | Demo sandbox | `MEMORYMESH_DEMO_DB` | `data/memorymesh_demo.db` |
| Dependency intelligence | Dependency workspace | `MEMORYMESH_DEPENDENCY_DB` | `data/dependency_workspace.db` |

Paths are read in `config.py`; a relative path is resolved from the project folder. All three databases
use the same schema and code; each workspace has its own page list (`ui/navigation.py`).

### Separation and protected files

`workspaces.py` checks the paths before any database is opened, and refuses to open:

- *My memory* and *Demo sandbox* (both of them) if they are the same file;
- the Dependency workspace (only it, so a wrong optional setting never blocks the Standard workspace) if it
  is the same file as either Standard database, is one of four files protected by name
  (`data/memorymesh.db`, `data/memorymesh_demo.db`, `data/dependency_demo.db`,
  `data/dependency_demo_sandbox.db`), or was created by `scripts/dependency_demo.py`, which marks its files
  with a SQLite `application_id`.

When a check fails, the sidebar shows the error and no page runs. Other guards:

- `demo.replay()` refuses any database except the configured demo database, or an in-memory one.
- `dependency_scenario.load()` (*Load guided example*) builds and checks the example in a private
  in-memory database. It then copies it in one `BEGIN IMMEDIATE` transaction, only into an empty,
  unprotected file, checking emptiness again under the lock.
- The Standard workspace's destructive controls need a fresh confirmation tick for each attempt. The
  Dependency workspace has no reset or replay control.

### Tables

`db.SCHEMA` (version 0) creates `sources`, `observations`, `entities`, `memories`, `evidence`,
`decisions`, `memory_history` and `llm_cache`. **Migration 1** adds `review_deferrals`:

- **Columns:** `memory_id`, `event` (`deferred` / `reopened`), `deferral_id`, `fingerprint` and `flags`
  (the flag structure covered), an optional `reason` and `review_after`, marks of the newest history,
  evidence and decision ids, and `created_at`.
- **Append-only, enforced by the database:** triggers refuse `UPDATE` and `DELETE`. A `reopened` row must
  name a `deferred` row of the same memory, and a deferral can be reopened at most once (a partial unique
  index).

### Schema versioning and migration

`schema.py` uses SQLite's `PRAGMA user_version`:

- A **new, empty** database is created at the latest version (1).
- An **existing** database is never migrated on open. A version-0 database works as before, but *Review
  later* reports itself unavailable and writes nothing.
- A database **newer** than the software is refused.
- Migration is explicit and runs on a **copy**: `scripts\migrate.py copy <source> <new file>` opens the
  source read-only and refuses existing files, the source, your memory database and the demo database. It
  runs each migration in one transaction with its version update, then proves every original row is
  unchanged (row fingerprints) and runs SQLite's integrity check; a failed copy is deleted.

### Transactions and locks

- Every ingest, review decision, revalidation action, link change and scenario load runs in **one
  transaction**, so memory is never half-updated.
- The app holds one re-entrant `WRITE_LOCK` for each complete write operation, across all sessions of the
  Streamlit process. It is never held while waiting for the AI. `BEGIN IMMEDIATE` excludes other processes.
- The add pages save only a **fresh** preview (state token), so a save never applies a forecast made on
  outdated data.

---

## 10. Application architecture

| Path | Role |
| --- | --- |
| `app.py` | Entry point: page configuration, logo and favicon, the shared sidebar (workspace, store, data controls), and navigation built from `ui/navigation.py`. A workspace switch opens that workspace's first page |
| `app_pages/` | One file per page; some files serve both workspaces. 12 files: `overview`, `capture`, `library`, `timeline`, `graph`, `intelligence`, `impact`, `ask`, `settings`, `dependency_overview`, `dependencies`, `revalidation` |
| `memorymesh/` | The engine; it has no Streamlit imports (table below) |
| `ui/` | Shared interface code: `state.py` (workspace, connection, write lock), `navigation.py`, `components.py`, `theme.py`, `graph_view.py`, `impact.py` (preview → confirm), `it_changed.py`, `still_true.py`, `review_later.py`, `manage_links.py` |
| `.streamlit/config.toml` | The Light and Dark themes (the only styling mechanism; no custom CSS, HTML or JavaScript) |
| `assets/branding/` | Logos, icons, favicon and page illustrations (SVG), and a brand preview sheet |
| `demo/` | Scripted demo events and questions, dependency example questions, and the 24 evaluation cases |
| `scripts/` | Command-line tools: setup check, demo, dependency demo, evaluation, benchmark and migration |
| `tests/` | pytest suite (2,030 tests on 8 December 2026), including Streamlit `AppTest` page tests; isolated temporary or in-memory databases only |
| `data/` | The default database files, and the evaluation dataset (`data/evaluation/`) |
| `docs/` | This document, the demonstration guide and the generated evaluation results |
| `benchmarks/results/` | Saved offline benchmark results |

### Engine modules (`memorymesh/`)

| Layer | Modules |
| --- | --- |
| Configuration and storage | `config.py`, `db.py`, `schema.py`, `workspaces.py` |
| Capture | `models.py`, `normalize.py`, `signals.py`, `extractor.py`, `llm.py`, `dependency_form.py`, `preview.py` |
| Decision and persistence | `engine.py`, `memory.py` |
| Explanation (read-only) | `evidence.py`, `confidence.py`, `dependency_impact.py`, `dependency_overview.py`, `graph.py` |
| Revalidation and link management | `revalidation.py`, `it_changed.py`, `review_later.py`, `dependency_manage.py` |
| Retrieval | `retrieval.py`, `dependency_answers.py` |
| Demonstration and measurement | `demo.py`, `dependency_scenario.py`, `evaluation.py`, `benchmark.py` |

---

## 11. Execution modes and external services

`EXTRACTION_MODE` (also selectable per note on the Add page) controls how text is read:

| Mode | Behaviour |
| --- | --- |
| `rules` | Rule-based extractor only. No network access and no API key needed |
| `auto` (default) | Gemini if an API key is configured, falling back to the rules if the AI is unavailable or its output is unusable |
| `llm` | Gemini only; an error if it is unavailable |

- **Rules-only is the verified mode.** Everything else works without any model: decisions, answers,
  support labels, dependency impact, revalidation and the graph are always rule-based. The benchmark
  confirms that rules-only operation makes no outbound connection.
- **Optional Gemini** (`llm.py`, REST, no SDK, temperature 0, replies cached in `llm_cache`) is used for
  exactly two things: extracting claims from text (`extract_with_llm`) and an optional one-sentence
  introduction above an answer. That introduction is sent only the question, and it is refused unless it
  is a single short line with no values, digits, citations or yes/no words.
- **AI output is never trusted directly.** Malformed claims are skipped; claims are checked against the
  text (`finalize_claim()`), and the engine decides.
- **The live Gemini integration has not been verified.** Every AI path is tested with simulated (mocked)
  replies only.
- **What leaves the computer:** nothing in `rules` mode or without a key. With a key in `auto` or `llm`
  mode, the text of each note is sent to Gemini; with the AI introduction ticked, the question is sent.

---

## 12. Technical limitations

- **Temporal model:** validity and belief periods at day granularity; not fully bi-temporal (section 4).
- **Support labels:** three qualitative, rule-based labels, not probabilities and not calibrated.
- **Source reliability:** a trust level assigned by the person; never learned, weighted or updated
  automatically.
- **Extraction:** the rule-based extractor reads simple, structured sentences about known attribute types.
  It does not understand arbitrary natural language.
- **Retrieval:** fixed question patterns answered by SQL and templates; not RAG, not open-ended reasoning,
  no embeddings.
- **Dependencies:**
  - four attributes only (Python version, Node.js version, database host, operating system);
  - entered through a form, never extracted from text;
  - a dependent subject of an existing link cannot be changed (remove and re-add).
- **Revalidation granularity:** a flag covers every active memory of a reached entity in a compatible
  environment. MemoryMesh does not judge whether a change actually breaks the dependent value; a person
  decides.
- **Schema:** *Review later* needs schema version 1. Older databases need an explicit migrated copy.
- **Workspaces:** the Dependency workspace cannot be reset from the app; a new file is used to start again.
- **Concurrency:** the write lock is per Streamlit process; other processes are excluded by SQLite's
  `BEGIN IMMEDIATE`. MemoryMesh is a single-user, local application with no authentication or multi-user
  model.
- **AI:** optional; live Gemini behaviour, token usage and latency with Gemini are not verified or
  measured.

These are current boundaries, not commitments. Possible future work is listed in
[LIMITATIONS.md, section 5](LIMITATIONS.md#5-future-improvement-opportunities-not-implemented) and is not
implemented.

---

## 13. Reference: pages, preview, attributes and the graph

Interface-level detail, kept here from earlier versions of the README.

### 13.1 Pages of each workspace

The main interface uses plain language; the formal decision labels (for example `REPLACE · supersede`)
stay visible as badges and in detailed views. The page lists are defined in `ui/navigation.py`.

**Standard memory**

| Group | Page | What it does |
| --- | --- | --- |
| | **Home** | A welcome written from the real counts; totals for active, historical and open-review memories, entities and sources; recent decisions told as sentences; items waiting for review; charts of decisions per day and per type. An empty database shows an empty state, never sample data |
| Remember | **Add something to remember** | Write one or two sentences, with who said it, how far to trust them (used the first time a source is seen), the date received and how to read it (extraction mode). Shows a preview of what would change; nothing is saved until you confirm. **Link two subjects** records a dependency (dependent subject, an upstream subject memory already knows, the attribute it depends on, the environment and an optional explanation), checked, previewed and confirmed the same way |
| Remember | **Your archive** | Search and filter every memory (entity, attribute, source, status) as a readable list or a table; open any memory's evidence and support |
| Remember | **How things changed** | For one entity and attribute: every value with its valid period per environment, the decisions behind each change, and the full change log |
| Remember | **Connections** | The memory graph (section 13.5) |
| Understand | **Things to review** | Claims waiting for a human decision, explained in plain language and side by side with the current value. Choices: accept the new claim, keep the current value, keep both, or (only for "no longer true" claims) end the current value |
| Understand | **See what will change** | The detailed impact preview: the decision, the reason, the value now and after you confirm, and every stored field that would change |
| Understand | **Ask about what you remember** | Plain-English questions answered only from memory, citing memory IDs (`[M3]`), with the memories used, their *Support* labels and reasons, and their evidence |
| Settings | **Settings & privacy** | Which database is shown and its row counts, how notes are read, exactly what leaves the computer, and how to choose Light or Dark. Read-only; settings live in `.env` |

**Dependency intelligence** (the same page files are reused where the work is the same, on this
workspace's database)

| Group | Page | What it does |
| --- | --- | --- |
| | **Dependency overview** | Counts of current memories, dependency links, upstream and downstream subjects, memories that need revalidation and ignored links; what may need revalidation, grouped by subject; the upstream changes that links watch. While the workspace is empty: **Load guided example** ([DEMO_GUIDE.md](DEMO_GUIDE.md), Act 3) |
| Dependencies | **Add or link subjects** | The adding page: a note, or **Link two subjects** |
| Dependencies | **Dependency graph** | The memory graph (section 13.5) for this workspace |
| Dependencies | **Manage dependencies** | Every dependency link with its state and problems; **Edit…** and **Remove…**, previewed first (section 6) |
| Understand | **Impact & revalidation** | Every flagged memory with its reasons and path; **Still true…**, **It changed…** and **Review later…**; **Report a change** for any current value (section 7) |
| Understand | **Things to review** | Claims waiting for a human decision in this workspace |
| Understand | **Ask about dependencies** | The Ask page for this workspace, with its own example questions (section 8) |
| Settings | **Settings & privacy** | As in Standard memory, for this workspace's database |

### 13.2 Memory Impact Preview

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

### 13.3 Supported attributes

`normalize.py` defines: Python version, Node.js version, database host, operating system, owner,
deadline, location, diet, libraries used (multi-valued) and one-off events, plus the four dependency
attributes of section 6. The AI extractor may also create other attributes. The rule-based extractor
only understands Python version, Node.js version, database host, diet, deadline, owner and simple
events.

### 13.4 Python and Node.js versions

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

### 13.5 The memory graph

The graph is built with NetworkX (`memorymesh/graph.py`) and drawn by Streamlit's built-in Graphviz
chart in the colours of the active Light or Dark mode (`ui/graph_view.py`):

- **Entity nodes** (filled boxes) and **memory nodes** (`M#`, value, environment and status, outlined
  in the status colour); past values have a dashed outline.
- **Attribute edges** from an entity to each of its memories.
- **History edges** (dashed, grey) from a newer value to the one it *replaced*, *corrected* or *ended*.
- **Dependency arrows** (bold, blue, labelled *depends on · Python version* and so on) from an active
  dependency memory to each **current** value of the watched attribute whose environment is compatible
  with the dependency's (equal, or either is `general`). When no such value is shown, the arrow points
  to the upstream entity's box. Historical values are never targets.
- **Revalidation markers:** a thick orange outline and a *Needs revalidation* line on flagged memories.
- **Ignored dependencies** are labelled *(ignored: depends on itself)* or *(upstream not in memory)* and
  get no arrow.
- **Removed and edited links** (Manage dependencies) stay as past values labelled *(link removed)* or
  *(link edited, now M#)*.

**Filters:**

- **Include past values** off shows only current and pending memories (historical, corrected and
  rejected memories are hidden); current dependency arrows stay.
- **One entity:** only that entity's memories are drawn. Its own dependencies are still shown, each
  pointing to the **upstream entity's box** (the upstream's values are filtered out). Dependencies that
  **other** entities have **on** the chosen entity are not shown, and neither are revalidation markers
  on other entities' memories. To see who depends on a subject, choose **With its dependency chain**.
- **With its dependency chain** (offered once one entity is chosen): the entity, every entity it depends
  on and every entity that depends on it, through any number of **current** dependency links (the same
  links impact detection uses; removed, ended, pending and ignored links are not followed, and loops
  end). A caption lists each one with its number of hops.
- **Environment:** only memories for that environment and those for every environment (the same
  compatibility rule as impact detection). Dependency arrows whose upstream value is hidden point to the
  upstream entity's box.
- **Arrows:** hide history arrows, dependency arrows or both; revalidation markers stay.

**Inspect** (below the graph): choose a memory or an entity to see its value, status, environment and
validity, every arrow it has in the current view explained in a sentence, its revalidation reasons, and
why a link is ignored, removed or edited, with links to Manage dependencies, Impact & revalidation and
How things changed where they apply. A summary line counts entities, memories, arrows of each kind,
marked memories and separate groups; past 150 memories the page suggests a narrower view.

All of this only reads the database. The view's choices are forgotten when you switch workspace. With
the default choices (All, past values on, All environments, both kinds of arrows) the graph is exactly
the one described above; with no dependencies stored, it is exactly as before the dependency features
were added.

---

## 14. Testing and test isolation

The full suite (`python -m pytest`) had 2,030 tests on 8 December 2026: 2,027 passed, 3 skipped and 0
failed (the 3 skipped tests need permission to create symbolic links, which Windows did not grant).

**How the tests are isolated from your data.** The tests do not use `data/memorymesh.db` or
`data/memorymesh_demo.db`:

- tests of the memory logic use **in-memory** SQLite databases;
- tests that run the app, the demo replay or `run_demo.py` point both database paths at **files in
  pytest's temporary folder** before anything is opened;
- every AI call is mocked, so no API key or internet connection is needed.

This isolation is set up in each test file (there is no project-wide guard), so a new test that opens
the app must redirect both database paths in the same way.

The tests cover the decision engine, date handling and corrections, review safety, Python and Node.js
version extraction (kept independent of each other), retrieval (current, as-of, known-at, history and
"ever" questions), unknown-entity refusals, malformed AI output, AI introductions, demo isolation, the
reset/replay confirmations, the impact preview (including stale previews and saving once only),
evidence, support labels, dependency attributes, direct and multi-hop impact, cycles,
self-dependencies, environments, confirmation clearing, the dependency graph, the two workspaces and
their database isolation, Still true, It changed, Review later, editing and removing links, the Dependency
overview, dependency-aware Ask, every page of the app, and the Light and Dark themes (including text
contrast).
