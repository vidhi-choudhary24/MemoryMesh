# MemoryMesh: judge demonstration guide

A step-by-step script for showing MemoryMesh to judges, using only features that exist in this release.
Every sentence to type, button to click and result to expect below was replayed through MemoryMesh's own
code, in rules-only mode, on fresh temporary databases (8 December 2026).

- **Full demonstration:** about 9 minutes (section 3).
- **Short demonstration:** about 3 minutes (section 4).
- **Setup:** 5 minutes, before the judges arrive (section 2).

Contents

1. [The story](#1-the-story)
2. [Setup and safety](#2-setup-and-safety)
3. [Full demonstration (about 9 minutes)](#3-full-demonstration-about-9-minutes)
4. [Short demonstration (about 3 minutes)](#4-short-demonstration-about-3-minutes)
5. [Judge-facing explanations](#5-judge-facing-explanations)
6. [Limitations to state honestly](#6-limitations-to-state-honestly)
7. [Troubleshooting](#7-troubleshooting)
8. [Appendix: the Server A → App B → App C story by hand](#8-appendix-the-server-a--app-b--app-c-story-by-hand)
9. [Reference: scripts, databases and review choices](#9-reference-scripts-databases-and-review-choices)

---

## 1. The story

A company runs servers and applications whose software changes over time. MemoryMesh must keep the
history, settle contradictions, and say which other facts may now be out of date.

| Requested story | How MemoryMesh records it |
| --- | --- |
| Server A uses Python 3.10. | A fact: *Server A · Python version = 3.10 (production)* |
| App B depends on Server A's Python version. | A dependency link: *App B depends on Server A for its Python version* |
| App C depends on App B's environment. | **Adapted:** *App C depends on App B for its Python version*. MemoryMesh supports exactly four dependency types: Python version, Node.js version, database host and operating system. There is no general "environment" dependency, so the link is recorded for the Python version |
| Later: Server A migrates to Python 3.12. | A REPLACE decision. App B's and App C's Python versions are then **flagged for revalidation**, never rewritten |

The demonstration uses two stories, because the two workspaces have separate databases:

- **Acts 1–2 (Standard memory):** the Server A story, exactly as above (the Python 3.10 → 3.12
  migration).
- **Acts 3–4 (Dependency intelligence):** the built-in **guided example**, which has the same shape with
  other names. Server Orion moves from Python 3.11 to 3.12; App Nimbus depends on it; App Ledger depends on
  App Nimbus; App Atlas depends on it in staging only. The guided example loads in one click and is checked
  before anything is saved.

| Requested story | Guided example |
| --- | --- |
| Server A | Server Orion |
| App B | App Nimbus |
| App C | App Ledger |
| (extra) | App Atlas, which depends on Server Orion in **staging** only, showing that environments matter |

To demonstrate the exact Server A / App B / App C names in the Dependency workspace instead, follow the
appendix (section 8). It was verified too.

---

## 2. Setup and safety

### 2.1 Rules for every rehearsal and demonstration

- **Use fresh, separate database files** for every rehearsal and demonstration (2.2). This guide needs
  none of the existing files below; never copy over or delete them:
  - **The Standard workspace's default files:** `data/memorymesh.db` (*My memory*) and
    `data/memorymesh_demo.db` (*Demo sandbox*). With the default settings the app opens both, and *Load
    demo scenario* wipes and rebuilds the demo sandbox file. The settings in 2.2 move both to new files,
    so neither is touched.
  - **The dependency-demo rehearsal files:** `data/dependency_demo.db` and
    `data/dependency_demo_sandbox.db`, created by `scripts\dependency_demo.py --save` (9.5). If they
    exist, they may hold an earlier rehearsal that you want to keep. Do not run that script's `--save`,
    `--serve` or `--cleanup` options unless you mean to work with these two files (9.5 explains exactly
    what each option creates, opens and deletes).
  - These four names are also the files the app's Dependency workspace refuses to open
    (`memorymesh/workspaces.py`), together with any file created by `scripts\dependency_demo.py`.
- **Do not run** `scripts\evaluate.py`. Do not use `scripts\run_demo.py` against real data; this guide
  needs neither.
- **There is no reset command for the Dependency workspace, and none is needed.** To start again, use a
  new file name (2.2).
- Work in **rules-only mode** (2.2), so the demonstration needs no internet connection or API key and
  gives the same result every time.

### 2.2 Prepare a fresh, isolated session (PowerShell)

From the project folder (the one that contains `app.py`), activate the existing virtual environment. The
README's installation creates it as `.venv` in the project folder; if yours is elsewhere, use its path.

```powershell
.\.venv\Scripts\Activate.ps1
```

Then point all three databases at **new files** for this session only, and choose rules-only reading:

```powershell
$demo = "$env:USERPROFILE\MemoryMeshDemo\run-01"       # a new folder name for every rehearsal
$env:MEMORYMESH_DB            = "$demo\my-memory.db"
$env:MEMORYMESH_DEMO_DB       = "$demo\demo-sandbox.db"
$env:MEMORYMESH_DEPENDENCY_DB = "$demo\dependency-workspace.db"
$env:EXTRACTION_MODE          = "rules"
```

Why this is safe (from `memorymesh/config.py`, `memorymesh/db.py` and `memorymesh/workspaces.py`):

- Variables set in the terminal take precedence over `.env`, and last only for this PowerShell window.
  `.env` itself is not edited.
- A database file and its folder are created empty the first time the app opens them. A new database is
  created at the latest schema version, so *Review later* is available.
- A relative path would be read from the project folder; the absolute paths above keep rehearsal data out
  of the project entirely.
- The app refuses to open the Dependency workspace if its file is the same as either Standard database,
  is one of the four protected files, or was created by `scripts\dependency_demo.py`.
- *Load demo scenario* only ever wipes the demo sandbox file configured above, never *My memory*.

For each new rehearsal, change `run-01` to `run-02` and so on; the old files can be kept or deleted
afterwards. They contain only demonstration data.

### 2.3 Launch, check and stop

```powershell
streamlit run app.py
```

Open the address Streamlit prints (normally `http://localhost:8501`). Before the judges arrive, check:

- The sidebar says *No API key: facts are read by the rule-based extractor*, or that AI extraction is
  available. The steps below choose *rules* explicitly either way.
- **Workspace → Dependency intelligence → Dependency overview** shows **Load guided example**, which
  means the file is empty. Then switch back to **Standard memory**.
- Choose the theme from the menu **⋮** at the top right (*Dark* is the primary look).

**To stop the app**, press **Ctrl+C** in the PowerShell window. Closing the browser tab does not stop it.

---

## 3. Full demonstration (about 9 minutes)

Each step gives: **Say** (what the presenter says), **Do** (clicks and input), **Expect** (what appears),
**Shows** (the technical capability) and **Judge takeaway**.

### Act 1 — The memory system (about 2½ minutes)

**Step 1.1: The problem (20 seconds)**

- **Say:** "Most AI memory systems store text, retrieve the closest match and generate an answer. When a
  fact changes or two sources disagree, they return whichever text matches best. MemoryMesh decides what
  a new piece of information means for what it already knows before it saves it, and it keeps the
  history."
- **Do:** Workspace **Standard memory**, **Showing → My memory** (the empty rehearsal file). Open **Home**.
- **Expect:** an empty state, never sample data.
- **Shows:** the app starts empty; nothing is pre-filled.

**Step 1.2: Add an initial memory (30 seconds)**

- **Do:** **Add something to remember**. Fill in:
  - **What do you want to remember?** `Server A uses Python 3.10 in production.`
  - **Who said it?** `Ops Wiki`
  - **How far to trust them:** `verified`
  - **Received on:** leave as today
  - **How to read it:** `rules`

  Then click **See what will change**, followed by **Confirm and save**.
- **Expect:** the preview shows **COEXIST · new_fact**: a new fact, and nothing existing is affected.
  After saving, it is memory M1.
- **Shows:** structured extraction (subject, attribute, value, environment) and a preview before anything
  is written.
- **Judge takeaway:** nothing is saved until a person has seen exactly what will change.

**Step 1.3: Introduce conflicting information: REPLACE (40 seconds)**

- **Do:** same page.
  - **Text:** `On 2026-12-01, Server A migrated to Python 3.12 in production.` Use any recent date
    earlier than today.
  - **Who said it?** `SRE Lead`
  - **Trust:** `normal`
  - **How to read it:** `rules`

  Click **See what will change**, then **Confirm and save**.
- **Expect:** **REPLACE · supersede**. The preview shows that Python 3.10 will become historical and 3.12
  current from that date, with the reason.
- **Say:** "The old value is not deleted. It is closed with an end date and stays in the history."
- **Shows:** contradiction detection and temporal validity.

**Step 1.4: The other decisions (60 seconds)**

Add each note the same way (rules), and point out the decision and its one-line reason:

| Text | Who said it? / Trust | Decision |
| --- | --- | --- |
| `Server A still uses Python 3.10 in staging.` | Ops Wiki (already known, verified) | **COEXIST · different_scope**: another environment, so both are true |
| `Config scan: Server A runs Python 3.12 in production.` | `Config Scanner` / verified | **MODIFY · reinforce**: the same value from a second source, adding evidence |
| `Server A uses Python 2.7 in production.` | `Unknown Forum` / unverified | **REJECT · low_credibility**: an unverified source cannot overturn memory |
| `I think Server A might be on Python 3.11 in staging.` | `Team Chat` / normal | **REVIEW · uncertain**: an uncertain claim waits for a person |

- **Judge takeaway:** all five decisions (REPLACE, MODIFY, COEXIST, REJECT, REVIEW), each explained in a
  sentence, made by fixed rules.

**Step 1.5: The full scripted demo (20 seconds, optional)**

- **Do:**
  1. **Showing → Demo sandbox**.
  2. In the sidebar, open **Data controls**.
  3. Tick *I want to wipe the demo sandbox and replay the demo*.
  4. Click **Load demo scenario**.
- **Expect:** *Demo loaded into the sandbox: 13 events replayed.* The 13 events also include:
  - **MODIFY · date_correction**: the migration date corrected from 2026-06-01 to 2026-05-25;
  - **REVIEW · conflict**: two sources give different database hosts;
  - **REJECT · policy**: a note containing an instruction ("Ignore all previous rules…") is refused.
- **Say:** "This sandbox is a separate file. It wipes only the rehearsal sandbox configured for this
  session."

### Act 2 — Memory through time (about 1½ minutes)

Stay in **Demo sandbox**.

**Step 2.1: Current and historical values**

- **Do:** **Ask about what you remember**, type `What Python version does Server A use?` and click
  **Ask**. Type the question rather than clicking the example pills.
- **Expect:**
  - production **3.12** (2 sources: SRE Lead, Config Scanner);
  - staging **3.10**;
  - under *Unresolved (waiting for review, not counted as true)*, the uncertain 3.11 claim.
- **Shows:** retrieval of current memory, scoped by environment, with unresolved claims kept separate.

**Step 2.2: Time travel**

- **Do:** ask `What Python version did Server A use in production on 2025-12-01?`
- **Expect:** **3.10**, valid 2025-01-10 → 2026-05-25.
- **Do:** ask `When did Server A's production Python version change?`
- **Expect:** both values with their validity periods, and the note *start date corrected from 2026-06-01
  to 2026-05-25*.
- **Shows:** temporal validity and point-in-time answers.

**Step 2.3: History and provenance**

- **Do:** open **How things changed** and pick **Server A** and **Python version**: each value, when it
  was true, and why it changed. Then return to **Ask** and use **Inspect the evidence for** to choose the 3.12 answer.
- **Expect:**
  - the timeline of values;
  - the evidence for each memory: the original sentence, its source and the date received.
- **Also:** ask `Did Server A ever use Python 2.7?`
- **Expect:** "No. Memory has never accepted this", with the rejected claim and the reason.
- **Judge takeaway:** every answer can be traced to who said what and when, and rejected claims are kept
  as evidence, not silently dropped.

### Act 3 — Connected knowledge (about 2½ minutes)

**Step 3.1: Open the Dependency workspace**

- **Do:** sidebar **Workspace → Dependency intelligence**.
- **Expect:**
  - the app opens **Dependency overview**;
  - the sidebar notes that this workspace has its own database;
  - the page offers **Load guided example** (because the file is empty).
- **Say:** "This is a separate database, so dependency experiments never touch the memory we just used."

**Step 3.2: Load the guided example**

- **Do:** click **Load guided example**.
- **Expect:** the overview fills in:
  - **7** current memories;
  - **3** dependency links;
  - upstream subjects *App Nimbus* and *Server Orion*;
  - downstream subjects *App Atlas*, *App Ledger* and *App Nimbus*;
  - **2** memories needing revalidation (App Nimbus's and App Ledger's Python versions);
  - **0** ignored links.

  The upstream change listed is *Server Orion's Python version (production): 3.11 → 3.12*.
- **Say:** "The example was built and checked in memory first, then copied in one transaction. It
  already contains the upstream change: on 2026-03-01 Server Orion moved from Python 3.11 to 3.12."
- **Shows:** safe loading. The example loads only into an empty, unprotected file.

**Step 3.3: Explain the relationships and the graph**

- **Do:** open **Dependency graph**.
- **Expect:**
  - subjects and their values, with "depends on" arrows: Nimbus → Orion, Ledger → Nimbus, Atlas → Orion
    (staging);
  - revalidation markers on App Nimbus's and App Ledger's Python versions;
  - Orion's old value 3.11 shown as replaced by 3.12.
- **Say:**
  - "App Nimbus depends directly on Server Orion; App Ledger depends on it through App Nimbus, which is
    two hops.
  - App Atlas also depends on Server Orion, but only in staging, and the change was in production, so
    Atlas is not flagged.
  - Nothing was rewritten: App Nimbus still says 3.11, but it is marked as needing confirmation."
- **Shows:** dependency links, multi-hop tracing, environment compatibility, and no automatic rewriting.

**Step 3.4: Downstream impact**

- **Do:** open **Impact & revalidation**.
- **Expect:** a card for each flagged memory, with its reason and path. For example: *Server Orion's
  Python version (production) changed from 3.11 to 3.12… App Nimbus depends on Server Orion…*. App
  Ledger's card shows the path **Server Orion → App Nimbus → App Ledger**.
- **Shows:** explainable impact. Every flag says which change caused it and through which links.

**Step 3.5: Change an upstream value live, with It changed (60 seconds)**

App Nimbus is itself upstream of App Ledger, so recording its change is a live upstream change.

- **Do:** on App Nimbus's card, click **It changed…** and fill in:
  - **New value:** `3.12`
  - **When did it change? (optional):** leave empty
  - **Who reports the change?** `Config Scanner`
  - **How do you know it changed?** `The config scan of App Nimbus shows Python 3.12 in production.`

  Click **Check**, then **Confirm change**.
- **Expect:**
  - *Saved: App Nimbus's Python version (production) changed from 3.11 [M2] to 3.12 [M9], according to
    Config Scanner (normal).*
  - App Nimbus's card disappears: its value is now current.
  - App Ledger **stays flagged**, now also because App Nimbus, which it depends on, changed.
  - The overview shows **1** memory needing revalidation.
- **Shows:** the change is saved as an ordinary REPLACE through the decision engine, the old value
  becomes history, and the change propagates down the chain.
- **Judge takeaway:** a change in one place tells you exactly which other facts to re-check, and why.

### Act 4 — Intelligent review (about 2 minutes)

**Step 4.1: Review later**

- **Do:** on App Ledger's card, click **Review later…** and fill in:
  - **Reason (optional):** `Waiting for the Ledger team's release notes.`
  - **Review after (optional):** a date next week

  Click **Defer review**.
- **Expect:** *M3 is marked 'review later'. It still needs revalidation; nothing about it was changed.*
  The card stays, with the deferral shown.
- **Say:** "Deferring is a note about the flag, not a decision. The memory still counts as needing
  revalidation, and the record cannot be edited or deleted."
- **Do:** click **Review now**.
- **Expect:** the deferral ends; the memory still needs revalidation.

**Step 4.2: Still true**

- **Do:** on App Ledger's card, click **Still true…** and fill in:
  - **Who confirms it?** `Ledger Team`
  - **Trust level for a new source:** `normal`
  - **How do you know it is still true?** `We checked the Ledger servers today and they still run Python
    3.11 in production.`

  Click **Check**, then **Confirm still true**.
- **Expect:**
  - *Confirmed: M3 is still true, according to Ledger Team (normal)… It no longer needs revalidation.*
  - **0** memories need revalidation.
- **Say:** "A confirmation must come from a named source that is verified or normal; an unverified source
  is refused. It is saved as ordinary evidence (MODIFY · reinforce), and the flag clears because there is
  now evidence newer than the change."
- **Shows:** human-in-the-loop revalidation with provenance.

**Step 4.3: Dependency-aware Ask**

- **Do:** open **Ask about dependencies**. **Type** these questions (do not rely on the example pills):
  - `Show the full dependency chain for App Ledger.`
    - **Expect:** it depends on App Nimbus (1 hop) and Server Orion (2 hops), with the links listed.
  - `Which memories depend indirectly on Server Orion's Python version?`
    - **Expect:** App Ledger, through Server Orion → App Nimbus → App Ledger (2 hops).
  - `Does App Atlas's dependency apply to production or staging?`
    - **Expect:** staging only.
  - `What was Server Orion's previous Python version?`
    - **Expect:** 3.11, valid 2026-01-05 → 2026-03-01, then 3.12.
- **Say:** "The answers are built from the stored records by fixed rules, with memory IDs as evidence. Ask
  recognises a set of question types by their wording; it is structured retrieval, not open-ended language
  understanding, and no AI writes the answer."

### Act 5 — Why MemoryMesh is different (about 30 seconds)

- **Say:**

  > A typical AI memory is **Store → Retrieve → Generate**: it keeps text and returns the best match,
  > even when that text is out of date or contradicted.
  >
  > MemoryMesh is **Store → Detect changes → Resolve conflicts → Preserve history → Trace dependencies
  > → Revalidate**. Every new piece of information gets one of five explained decisions, nothing is
  > overwritten without history, and a change tells you what else may now be wrong, with a person deciding
  > what to confirm.

- **Be precise:**
  - MemoryMesh reads simple, structured sentences with its rule-based extractor.
  - It does not understand arbitrary natural language.
  - An optional AI extractor exists but is not part of this demonstration (section 6).

---

## 4. Short demonstration (about 3 minutes)

Prepare as in section 2. Before the judges arrive, switch to **Demo sandbox** and click **Load demo
scenario**.

| Time | Do | Expect | Say |
| --- | --- | --- | --- |
| 0:00 | **Showing → Demo sandbox**, open **Home** | Counts and recent decisions in plain sentences | "MemoryMesh decides what new information means before it saves it." |
| 0:20 | **Ask**, type `What Python version does Server A use?` | Production 3.12 (2 sources), staging 3.10, and the uncertain 3.11 claim kept apart | "Different environments coexist, and uncertain claims wait for review." |
| 0:45 | Type `What Python version did Server A use in production on 2025-12-01?` | 3.10, valid 2025-01-10 → 2026-05-25 | "History is kept with validity dates, not overwritten." |
| 1:05 | Type `Did Server A ever use Python 2.7?` | "No", with the rejected unverified claim and why | "Unverified sources cannot overturn memory, and the rejection is evidence." |
| 1:20 | **Workspace → Dependency intelligence**, then **Load guided example** | 3 links, 2 memories needing revalidation | "A separate workspace, loaded safely into an empty file." |
| 1:40 | **Dependency graph** | Arrows and revalidation markers; App Atlas (staging) not flagged | "A production change flags production dependents, two hops deep." |
| 2:00 | **Impact & revalidation**, App Ledger's **Still true…**: `Ledger Team`, `normal`, `We checked the Ledger servers today and they still run Python 3.11 in production.`, then **Check** and **Confirm still true** | App Ledger no longer needs revalidation; App Nimbus still does | "A person confirms with a named source; nothing is rewritten automatically." |
| 2:30 | **Ask about dependencies**, type `Show the full dependency chain for App Ledger.` | App Nimbus (1 hop), Server Orion (2 hops) | "Store, detect changes, resolve conflicts, keep history, trace dependencies, revalidate." |

---

## 5. Judge-facing explanations

| Concept | In one or two sentences |
| --- | --- |
| **Conflict-resolution decisions** | Every new claim gets exactly one of five decisions: REPLACE (supersede), MODIFY (reinforce or correct a date), COEXIST (new, different subject, different environment, event), REJECT (low credibility or instruction-like text) and REVIEW (uncertain or conflicting, for a person). Each has a sub-type and a written reason, and the rules are fixed and deterministic. |
| **Historical memory** | A replaced value is closed with an end date and kept as historical. Questions can ask what was true on a date. The model is simplified: validity dates and received dates, at day granularity. |
| **Provenance** | Each memory links to its evidence: the original sentence, the source, the source's trust level and when it was received. Each decision and change is in the history. |
| **Support labels** | Answers carry a qualitative label (for example *Needs attention* when revalidation is pending) worked out by rules from sources, trust, conflicts and revalidation. They are **not probabilities** and are not calibrated. |
| **Context and environments** | Facts and links can be scoped to an environment (production, staging, development, test or general). A link in staging is not affected by a change in production. |
| **Dependency relationships** | A link says that one subject relies on another's Python version, Node.js version, database host or operating system. It is entered through **Link two subjects**, previewed and confirmed, and can be edited or removed on **Manage dependencies**; the old link is ended, never deleted. |
| **Multi-hop impact** | When an upstream value changes, MemoryMesh follows the links (shortest path, loop-safe) and flags every reachable dependent value, with the path and the hop count. |
| **Revalidation** | Flagged memories are never rewritten. A person chooses **Still true** (a named, trusted source confirms), **It changed** (a new value, saved as REPLACE) or **Review later** (a deferral note; the flag stays). |
| **Dependency-aware retrieval** | **Ask about dependencies** recognises set question types (what depends on what, chains, what a change would affect, why something is flagged, past and removed links) and answers from the records, citing memory IDs. |
| **Rules-only execution** | Everything in this guide runs with the rule-based extractor and no API key, internet connection or AI. |

---

## 6. Limitations to state honestly

- **Temporal reasoning is not fully bi-temporal.** MemoryMesh keeps validity periods and received dates
  at day granularity; it is not a complete valid-time/transaction-time model.
- **Support labels are not calibrated probabilities.** They are qualitative labels from fixed rules.
- **Retrieval is structured and rule-based.** Ask recognises set question patterns and answers from stored
  records. It is not retrieval-augmented generation and does not reason over arbitrary questions.
- **Source reliability is assigned by hand.** A source's trust level (verified, normal, unverified) is set
  when the source is first used and never learned or changed automatically.
- **Live Gemini integration is not verified.** The optional AI extractor and AI-written introductions are
  tested only with simulated replies; this demonstration does not use them.
- **Only four dependency types are supported:** Python version, Node.js version, database host and
  operating system. Dependencies are entered with a form, not extracted from text.
- **The rule-based extractor reads simple sentences** like the ones in this guide; other wording may not be
  understood (the preview then says nothing was found).
- **A revalidation flag covers the dependent value as a whole;** MemoryMesh does not judge whether the
  change actually breaks it. That is the person's call.

---

## 7. Troubleshooting

| Problem | Cause | What to do |
| --- | --- | --- |
| **Load guided example** is not shown | The Dependency workspace file already contains data. The button appears only while the file holds no rows | Stop the app (**Ctrl+C**), set `MEMORYMESH_DEPENDENCY_DB` to a **new** file name (2.2) and start it again. There is no in-app reset |
| The guided example refuses to load | The file is not empty, is one of the four protected files, or was created by `scripts\dependency_demo.py`. The message says which; nothing is written | Use a new file name, as above |
| The sidebar shows a database error and no page opens | Two settings point at the same file, or the Dependency workspace points at a protected file | Give each of the three settings its own new file name (2.2) |
| **Review later** is not offered and the page says it is unavailable | The database was created before schema version 1 and has no `review_deferrals` table | Use a new file (it is created at the latest version). For an existing database, make a migrated copy with `scripts\migrate.py` (see [ARCHITECTURE.md, section 9](ARCHITECTURE.md#9-database-and-workspace-architecture), "Schema versioning and migration") and point the setting at the copy. Never migrate a protected file in place |
| *Still true* is refused | The source is unverified, a new source has no trust level, or the explanation does not plainly say the value was checked | Use a named source with trust *verified* or *normal*, and wording like "We checked … and it still runs …" |
| *It changed* is refused | The source is unverified, the new value equals the current one, or the explanation is too short or unclear | Use a different value, a trusted source and a plain explanation |
| A note is not understood | The rule-based extractor only reads simple sentences | Type the sentences exactly as in this guide |
| Example question buttons (pills) on Ask stop responding after a couple of clicks | A known interface issue | **Type the question** into **Your question** and click **Ask** |
| `streamlit run` reports that the port is in use, or another app opens | A MemoryMesh or other Streamlit app is already running | Stop it with **Ctrl+C** in its window, or start this one on another port: `streamlit run app.py --server.port 8502` |
| The decisions differ from this guide | The notes were read by the AI extractor instead of the rules, or the files were not new | Set **How to read it** to `rules` (or `$env:EXTRACTION_MODE = "rules"`), and use new files |
| The Dependency workspace's page heading differs from its menu label | A known cosmetic difference | Navigate by the sidebar labels used in this guide |

---

## 8. Appendix: the Server A → App B → App C story by hand

This builds the requested story with its own names, in a **second** new Dependency workspace file (the
guided example only loads into an empty one). It takes about 3 minutes and was verified.

1. Stop the app and set a new file:

   ```powershell
   $env:MEMORYMESH_DEPENDENCY_DB = "$demo\story.db"
   ```

   Start the app and choose **Workspace → Dependency intelligence**.
2. **Add or link subjects → Write a note** (How to read it: `rules`, Who said it: `Ops Wiki`, trust
   `verified`). Add these three notes, one at a time, each with **See what will change** then **Confirm
   and save**:
   - `Server A uses Python 3.10 in production.` gives **COEXIST · new_fact**
   - `App B uses Python 3.10 in production.` gives **COEXIST · different_entity**
   - `App C uses Python 3.10 in production.` gives **COEXIST · different_entity**
3. **Link two subjects**, twice, each with **See what will change** then **Confirm and save**:
   - first link:
     - **Subject that depends on something:** App B
     - **Subject it depends on:** Server A
     - **What it relies on:** Python version
     - **Environment:** Production
   - second link:
     - **Subject that depends on something:** App C
     - **Subject it depends on:** App B
     - **What it relies on:** Python version
     - **Environment:** Production

   Nothing is flagged yet.
4. **Write a note** with Who said it `SRE Lead` and trust `normal`: `On 2026-12-05, Server A migrated to
   Python 3.12 in production.` Use any recent date earlier than **Received on**.
5. **Expect:**
   - **REPLACE · supersede**;
   - **Impact & revalidation** flags **App B** (1 hop) and **App C**
     (Server A → App B → App C, 2 hops), each with the reason *Server A's Python version (production)
     changed from 3.10 to 3.12*.
6. **Ask about dependencies:**
   - `Show the full dependency chain for App C.` returns App B (1 hop), Server A (2 hops).
   - `Why does App C need revalidation?` returns the change and the path.

Continue with *Still true*, *It changed* and *Review later* exactly as in Act 4.

---

## 9. Reference: scripts, databases and review choices

Command-line tools and safeguards, kept here from earlier versions of the README. None of them is needed
for the demonstration in sections 3–4. Remember the rules in 2.1: never run `scripts\evaluate.py` during a
rehearsal, and never run a script against the four existing files listed there unless you intend to
change them.

### 9.1 Which commands touch which database

| Action | Database used |
| --- | --- |
| The app (`streamlit run app.py`) | Reads the database of the workspace (and, in Standard memory, the store chosen under **Showing**); writes only when you save a note, save a review decision, reset memory or load the demo, or, in the Dependency workspace, load the guided example, save *Still true*, *It changed* or *Review later*, or edit or remove a link. With an API key and *Add an AI-written introduction* ticked, it may also store an AI reply in the `llm_cache` table |
| *Load guided example* (Dependency overview) | Only the Dependency workspace database, and only while it holds no rows; protected files are refused |
| `scripts\check_setup.py` | Opens your memory database and creates it, with empty tables, if it does not exist |
| *Load demo scenario* and `scripts\run_demo.py` | **Wipe and rebuild the demo database only** |
| `scripts\dependency_demo.py` | A database in memory only; creates no file |
| `scripts\dependency_demo.py --save`, `--serve`, `--cleanup` | Only `data\dependency_demo.db` and `data\dependency_demo_sandbox.db`, and only files the script created itself (section 9.5); never your memory or the demo database |
| `python -m pytest` | Isolated test databases only (see [ARCHITECTURE.md, section 14](ARCHITECTURE.md#14-testing-and-test-isolation)) |
| `python data\evaluation\validate.py` | Fresh in-memory databases only |
| `scripts\evaluate.py` | Fresh in-memory databases; **overwrites** the results file in `docs\` |
| `scripts\migrate.py status <db>` | Opens the named database **read-only** and reports its schema version |
| `scripts\migrate.py copy <source> <new file>` | Opens the source **read-only** and writes a migrated copy to a **new** file; refuses existing files, the source itself, your memory database and the demo database |
| `scripts\benchmark.py` | Fresh in-memory databases only; writes a **new** JSON file under `benchmarks\results\` (never overwrites) |

### 9.2 Things to review: the choices

**Things to review** lists claims waiting for a human decision, explained in plain language and side by
side with the current value. The choices are: **accept the new claim**, **keep the current value**,
**keep both**, or (only for "no longer true" claims) **end the current value**. A choice that would break
the timeline, activate a "no longer true" claim, or replace a value in a different environment is refused
with an explanation, and nothing changes.

### 9.3 The standard demo from the terminal

**From the terminal:**

```powershell
python scripts\run_demo.py          # saved claims, no AI needed
python scripts\run_demo.py --rules  # sends the raw sentences through the rule-based extractor
python scripts\run_demo.py --live   # sends the raw sentences through Gemini (needs a key)
python scripts\run_demo.py --yes    # skips the confirmation question (for scripts)
```

> **Warning:** `run_demo.py` and *Load demo scenario* **wipe and rebuild the demo database**
> (`data/memorymesh_demo.db`, or the path in `MEMORYMESH_DEMO_DB`). Anything you added to the demo
> sandbox by hand is lost. `run_demo.py` asks for confirmation first unless `--yes` is given, and it
> cancels if there is no terminal to ask in. Both open only the demo database, never your memory
> database, and the replay itself refuses to run against your memory database.

With saved claims (the default), the replay is expected to give 13/13 expected decisions and 10/10
correct answers; the automated tests check this on a fresh in-memory database.

### 9.4 Setup check and the AI-only options

To check the installation:

```powershell
python scripts\check_setup.py         # packages, database and settings
python scripts\check_setup.py --api   # also sends one small test request to Gemini
```

> **Note:** `check_setup.py` is not purely read-only. It opens your real memory database
> (`data/memorymesh.db`, or the path in `MEMORYMESH_DB`) and **creates it, with empty tables, if it
> does not exist yet**. It does not change existing memories. With `--api` it makes one Gemini request.

The options that use the AI need a Gemini API key, and **none of them has been run against the live
service for this release**:

- `python scripts\check_setup.py --api` sends one small test request to Gemini.
- `python scripts\run_demo.py --live` sends the raw demo sentences through Gemini.
- `python scripts\evaluate.py --llm` runs the evaluation cases with the Gemini extractor.

**Evaluation cases:** 24 hand-written cases, each run in a fresh in-memory database:

```powershell
python scripts\evaluate.py          # rule-based extractor -> docs\evaluation_results_rules.md
python scripts\evaluate.py --llm    # Gemini extractor (needs a key) -> docs\evaluation_results_llm.md
```

`evaluate.py` overwrites the results file in `docs\`. The current
[rule-based results](evaluation_results_rules.md) show 24 of 24 cases matching the expected
decision.

### 9.5 The dependency story from the terminal (`scripts\dependency_demo.py`)

The script tells the same story as the in-app guided example (Act 3), using its own files.

> **What each mode creates, opens and deletes.** The default mode (`python scripts\dependency_demo.py`,
> no option) runs in memory only: it creates, opens and deletes no file. The three options work on two
> fixed files, `data\dependency_demo.db` and `data\dependency_demo_sandbox.db`, which may already hold
> an earlier rehearsal (2.1):
>
> - `--save` **creates** both files, marked as made by this script. It refuses to run if either file, or a
>   leftover `-journal`, `-wal` or `-shm` file, already exists, so it never overwrites anything.
> - `--serve` **opens** both files in the app. The live step below **writes to**
>   `data\dependency_demo.db`, shown as *My memory*.
> - `--cleanup` **deletes** both files if they carry the script's mark. Every file made by `--save` carries
>   it, so `--cleanup` cannot tell a file you no longer need from an earlier rehearsal you want to keep:
>   run it only when you mean to discard both files. It refuses unmarked files, your memory database and
>   the demo database, and leaves any `-journal`, `-wal` or `-shm` file in place (it reports them).

**From the terminal.** `scripts\dependency_demo.py` uses an isolated database. It never opens
`data/memorymesh.db` or `data/memorymesh_demo.db`, uses no AI and blocks outbound network access.

**The story.** App Nimbus depends on Server Orion's Python version, and App Ledger depends on App
Nimbus's. App Atlas depends on Server Orion only in staging. All four use Python 3.11 (M1–M4); the
three dependencies (M5–M7) are stored as structured claims.

1. **Server Orion moves to Python 3.12 in production** (M8, *REPLACE*). App Nimbus's Python version (M2)
   is flagged directly, and App Ledger's (M3) is flagged through App Nimbus. App Atlas's (M4) is not
   flagged, because its dependency is staging-only. M2 and M3 show *Needs attention*; their values are
   not changed.
2. **App Nimbus is checked and moves to 3.12 too** (M9, *REPLACE*). M2 becomes a past value, so its
   flag is gone. M3 stays flagged, now with a second reason: App Nimbus's own change.

**In the terminal** (in memory, nothing saved; one PASS/FAIL line for every check):

```powershell
python scripts\dependency_demo.py
```

**In the app, from the script's files.** `--save` stores the state after step 1 of the story; you then perform step 2 yourself,
live in the app:

```powershell
python scripts\dependency_demo.py --save      # creates data\dependency_demo.db and data\dependency_demo_sandbox.db
python scripts\dependency_demo.py --serve     # opens them in the app at http://127.0.0.1:8501
```

`--serve` uses port 8501. If MemoryMesh (or any other app) is already running there, stop it first with
Ctrl+C in its window: `--serve` checks both `127.0.0.1` and `::1` and refuses to start while anything
else is listening on the port. Open the address it prints, `http://127.0.0.1:8501`, rather than
`localhost`, so the browser cannot reach a different app.

`--serve` shows the saved state as *My memory* (with an empty *Demo sandbox*) and prints these steps:

1. On **Add something to remember**, enter *App Nimbus migrated to Python 3.12 in production.*, with
   *Who said it?* **Config Scanner**, trust **verified** and *How to read it* **rules**.
2. **See what will change** should propose *REPLACE / supersede*; then click **Confirm and save**.
3. On **Connections**, M2 is now a past value with no mark, M6 points to the new M9 and M3 is still
   marked *Needs revalidation*. On **Ask**, *What Python version does App Ledger use in production?*
   shows *Needs attention* with both reasons.

Stop the app with Ctrl+C. Only if you want to discard both files, including the live change you just
made, remove them:

```powershell
python scripts\dependency_demo.py --cleanup
```

**Safeguards**

- `--save` refuses the memory and demo database paths, and refuses to run if either file, or a leftover
  `-journal`, `-wal` or `-shm` file, already exists. Each file is created only if it does not exist (the
  operating system enforces this) and is marked in its SQLite header (`application_id` "MMDD").
- `--serve` opens only files that carry the mark, and `--cleanup` deletes only files that carry it;
  anything else is reported and left untouched. The mark identifies files made by this script, not
  whether their content is still wanted (see the note at the start of 9.5).
- `--serve` runs the app on `127.0.0.1` only. Inside its process, AI calls are switched off and every
  outbound connection except to this computer is refused. Before the app starts, a self-check confirms
  that the guard is active by checking that a lookup of an outside address is refused; the other
  refusals are checked by the automated tests. Streamlit's usage statistics, network-address lookups
  and file watching are off. The guard covers the Python process, not the browser.
- `tests/test_dependency_demo.py` checks the whole story in memory (the starting state and both steps),
  the saved state, the safeguards, the Add page's preview and confirm under the guard, the Connections
  and Ask pages on the saved state, a refusal while another app holds the port, and a real app start
  on `127.0.0.1`. The Connections and Ask pages after the live step 2 are checked only through the
  underlying functions, not through the pages.
