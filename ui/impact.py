"""The preview -> confirm / discard workflow, shared by "Add something to remember" and
"See what will change" (the impact preview).

A preview is kept in session state together with the database it was made on. Confirm runs
preview.commit(), which refuses a stale preview. The commit runs inside state.write_connection(): the
staleness check and the save are one operation under the app's write lock, on a dedicated connection, so
no other session can write in between (and saving the same preview twice is refused as stale).

Rapid clicks (Stage 4D-2A; the same pattern as ui/still_true.py). Every st.session_state access is a point
where Streamlit may stop a callback because a further click is waiting, and with fast reruns (the default)
that click's run starts at once in a new thread while the stopped one carries on with the save. So:
  * each preview gets an _Attempt, registered before the preview itself; Confirm claims it under the
    attempt's own lock (a second click, in any thread, finds it claimed and saves nothing);
  * from the claim to the end of the save (_save) nothing touches session state; the outcome is put on the
    attempt by plain assignment and attempt.finished is set on every path, exceptions included;
  * the preview stays in session state until the outcome is stored, so a click stopped before the claim
    loses nothing (the next click retries); _settle() then shows the outcome and removes the preview;
  * the forms and the panel call _wait_for_save() first: a run started while another thread is still
    saving waits for it (at most SAVE_WAIT_SECONDS), then settles; if it is still running, the panel says
    "Saving…" and claims nothing.

"Link two subjects" (link_form) uses the same workflow for one structured dependency: it is checked by
dependency_form.check(), previewed with preview.preview(..., claims=...), and saved by the same Confirm.
"""
import sqlite3
import threading
from typing import Any, Callable, Optional
from datetime import date, datetime

import pandas as pd
import streamlit as st
from streamlit.runtime.scriptrunner import get_script_run_ctx

from memorymesh import config, db, dependency_form
from memorymesh.memory import MAX_NOTE_CHARS
from memorymesh.normalize import DEPENDENCY_ATTRIBUTES, attribute_label, is_vague_entity, upstream_attribute
from memorymesh.preview import StalePreview, commit, preview

from . import components as ui
from . import navigation, state
from .theme import DECISION_PHRASES, DECISION_PREVIEW_PHRASES

FIELD_LABELS = {"status": "status", "value": "value", "scope": "scope", "valid_from": "valid from",
                "valid_from_approx": "start date estimated", "valid_to": "valid to",
                "superseded_at": "stopped being believed"}


def _keys(prefix: str) -> dict:
    return {k: f"{prefix}_{k}" for k in ("preview", "result", "message", "link", "attempt")}


SAVE_WAIT_SECONDS = 30      # how long a page run waits for a save still running in another thread


TRUST_LEVELS = ["normal", "verified", "unverified"]
# Set by the Connections page: the Add page then opens on "Link two subjects"
OPEN_LINK_KEY = "capture_open_link"


def _show(value) -> str:
    if value is None:
        return "—"
    return {0: "no", 1: "yes"}.get(value, str(value)) if isinstance(value, int) else str(value)


# ---------------- saving: one attempt per preview ----------------

class _Attempt:
    """The save of one preview. Registered when the preview is made and shared by every run and thread that
    sees it; while saving only its plain attributes and its own lock are used, never session state."""

    def __init__(self, store: str, result):
        self.store, self.result = store, result
        self._claim = threading.Lock()
        self.claimed = False                     # a Confirm click took it (at most once)
        self.report = None                       # the saved report, on success
        self.message: Optional[tuple] = None     # ("error", text) when nothing was saved
        self.finished = threading.Event()        # set once claimed and the save is over, whatever happened
        self.settled = False                     # the outcome has been put in session state

    def claim(self) -> bool:
        with self._claim:
            if self.claimed:
                return False
            self.claimed = True
            return True


def _register(prefix: str, store: str, result) -> None:
    """Hold a new preview: its attempt first, so a held preview always has one."""
    keys = _keys(prefix)
    st.session_state[keys["attempt"]] = _Attempt(store, result)
    st.session_state[keys["preview"]] = (store, result)


def _save(attempt: "_Attempt", same_store: bool) -> None:
    """Everything between the claim and the end of the save. Touches no session state (nothing here can be
    stopped by a further click) and always sets attempt.finished."""
    try:
        if not same_store:
            attempt.message = ("error", "This preview was made on another database. Nothing was saved; "
                                        "preview again.")
            return
        result = attempt.result
        try:
            with state.write_connection(attempt.store) as conn:   # check and save: one operation
                report = commit(conn, result)
        except StalePreview as exc:
            attempt.message = ("error", f"Nothing was saved. {exc}")
            return
        except (sqlite3.Error, ValueError) as exc:
            # The memory changes run in one transaction, which SQLite rolls back when it fails
            attempt.message = ("error", _not_saved(str(exc)))
            return
        if report.error or not report.outcomes:
            # ingest() reports a failed extraction without raising: never show it as saved
            attempt.message = ("error", _not_saved(report.error or "no facts were found"))
            return
        attempt.report = report
    except BaseException as exc:
        attempt.message = ("error", "The save stopped with an unexpected error "
                                    f"({type(exc).__name__}: {exc}). Whether anything was saved is not known: "
                                    "check Your archive before trying again.")
        raise
    finally:
        attempt.finished.set()


def _settle(prefix: str, attempt: "_Attempt") -> None:
    """Put a finished attempt's outcome in session state and remove its preview. Safe to repeat: a run
    stopped by a further click leaves it to the next run."""
    if attempt.settled or not attempt.finished.is_set():
        return
    keys = _keys(prefix)
    if attempt.report is not None:
        st.session_state[keys["result"]] = (attempt.result, attempt.report)
    elif attempt.message is not None:
        st.session_state[keys["message"]] = attempt.message
    held = st.session_state.get(keys["preview"])
    if held is not None and held[1] is attempt.result:
        st.session_state.pop(keys["preview"], None)
        st.session_state.pop(keys["link"], None)
    if st.session_state.get(keys["attempt"]) is attempt:
        st.session_state.pop(keys["attempt"], None)
    attempt.settled = True


def _in_flight(prefix: str) -> Optional["_Attempt"]:
    attempt = st.session_state.get(_keys(prefix)["attempt"])
    return attempt if isinstance(attempt, _Attempt) and attempt.claimed else None


def _wait_for_save(prefix: str) -> None:
    """Called before anything is drawn: wait for a save still running in a run a further click stopped,
    then put its outcome in session state, so this run shows the state after the save."""
    attempt = _in_flight(prefix)
    if attempt is not None:
        attempt.finished.wait(SAVE_WAIT_SECONDS)
        _settle(prefix, attempt)


# ---------------- actions (button callbacks: they run before the next script run) ----------------

def _confirm(prefix: str) -> None:
    keys = _keys(prefix)
    held = st.session_state.get(keys["preview"])
    if held is None:
        return
    store, result = held
    attempt = st.session_state.get(keys["attempt"])
    if not isinstance(attempt, _Attempt) or attempt.result is not result:
        attempt = _Attempt(store, result)                  # a preview held without one (never by this module)
        st.session_state[keys["attempt"]] = attempt
    same_store = store == state.current_store()
    if not attempt.claim():                    # the last step before the save; a further click stops here
        return
    _save(attempt, same_store)
    _settle(prefix, attempt)


def _not_saved(reason: str) -> str:
    # ingest() stores the text itself first, so after a failure the note may be on record (marked as
    # failed): say exactly what was and was not kept
    return (f"No memory was saved: {reason.rstrip('. ')}. The note itself may have been recorded (marked as "
            "failed), but no fact from it was stored and your memories are unchanged. Preview again to retry.")


def _cancel(prefix: str) -> None:
    if _in_flight(prefix) is not None:         # being saved: Discard is not offered then; never drop it
        return
    st.session_state.pop(_keys(prefix)["attempt"], None)
    st.session_state.pop(_keys(prefix)["preview"], None)
    st.session_state.pop(_keys(prefix)["link"], None)
    st.session_state[_keys(prefix)["message"]] = ("info", "Preview discarded. Nothing was saved.")


def _copy_of(store: str) -> str:
    """How a store is named inside a sentence."""
    return {state.MY_MEMORY: "your memory", state.DEMO_SANDBOX: "the demo sandbox",
            state.DEPENDENCY_WORKSPACE: "the dependency workspace"}.get(store, store)


def _held_elsewhere(prefix: str) -> Optional[str]:
    """The store of an unsaved preview made on the *other* database, or None. A new preview is refused
    while one exists, so it is never replaced without the person choosing to discard it."""
    held = st.session_state.get(_keys(prefix)["preview"])
    if held and held[0] != state.current_store():
        st.session_state[_keys(prefix)["message"]] = (
            "warning", f"Nothing was previewed. You still have an unsaved preview for **{held[0]}**, and only "
                       f"one preview is kept at a time. Discard it below to preview this in "
                       f"**{state.current_store()}**, or switch back to {held[0]} to confirm it.")
        return held[0]
    return None


def marked(key: str, label_of: Callable[[Any], str], default: Any) -> Callable[[Any], str]:
    """format_func for a segmented control: the chosen option gets a check mark and bold text in the theme's
    named green (it follows Light and Dark), so it stands out without relying on the outline colour alone.
    The label is recomputed on every run, so the control must not be inside a form. Outside a script run
    (a test harness formatting a value) the plain label is returned: what a browser sends for an option
    that was not selected when the page was drawn."""
    def label(option) -> str:
        text = label_of(option)
        if get_script_run_ctx() is None:
            return text
        return f":green[:material/check: **{text}**]" if st.session_state.get(key, default) == option else text
    return label


# ---------------- rendering ----------------

def input_form(prefix: str, submit_label: str = "See what will change") -> None:
    """The writing form. Submitting runs a preview only; nothing is saved."""
    _wait_for_save(prefix)
    conn = state.conn()
    sources = {r["name"]: r["trust_level"] for r in conn.execute("SELECT name, trust_level FROM sources")}
    with st.form(f"{prefix}_form", border=False):
        text = st.text_area("What do you want to remember?", height=150, max_chars=MAX_NOTE_CHARS,
                            placeholder="Server A moved to Python 3.12 on 2026-06-01.",
                            help=f"Up to {MAX_NOTE_CHARS:,} characters: a few sentences. Split longer text "
                                 "into separate notes.")
        st.caption("ABOUT THIS NOTE")
        c1, c2, c3, c4 = st.columns(4)
        source = c1.text_input("Who said it?", value="Me", help="The person or system this came from.")
        trust = c2.selectbox("How far to trust them", ["normal", "verified", "unverified"],
                             help="Used only the first time a source name is seen.")
        received = c3.date_input("Received on", value=date.today())
        modes = ["auto", "llm", "rules"]
        mode = c4.selectbox("How to read it", modes,
                            index=modes.index(config.EXTRACTION_MODE) if config.EXTRACTION_MODE in modes else 0,
                            help="auto: AI with automatic fallback to rules · llm: AI only · rules: no AI")
        submitted = st.form_submit_button(submit_label, type="primary", icon=":material/compare_arrows:")
    if source.strip() in sources:
        st.caption(f"*{source.strip()}* is a source MemoryMesh already knows, trusted as "
                   f"**{sources[source.strip()]}**.")
    if submitted:
        keys = _keys(prefix)
        if _held_elsewhere(prefix):
            return
        st.session_state.pop(keys["result"], None)
        observed = received.isoformat() + "T" + datetime.now().strftime("%H:%M:%S")
        with st.spinner(f"Trying it on a disposable copy of {_copy_of(state.current_store())}..."):
            result = preview(conn, text, source, trust, observed_at=observed, mode=mode)
        _register(prefix, state.current_store(), result)


def _relies_on(attribute: str) -> str:
    return attribute_label(upstream_attribute(attribute))


def _scope_label(scope: str) -> str:
    return "General (every environment)" if scope == "general" else scope.capitalize()


def link_form(prefix: str) -> None:
    """Link two subjects: one structured dependency. Submitting checks it with dependency_form.check() and
    previews it on a disposable copy; nothing is saved until Confirm."""
    _wait_for_save(prefix)
    conn = state.conn()
    names = [n for n in db.entity_names(conn) if not is_vague_entity(n)]
    if not names:
        ui.empty_state("No subjects yet", "A link needs a subject to depend on. Write a note about it first "
                       "(for example its Python version), then come back to link to it.", icon="add_link")
        return
    sources = {r["name"]: r["trust_level"] for r in conn.execute("SELECT name, trust_level FROM sources")}
    # Not an st.form: inside a form a click does not rerun, so the selected-option marker could not follow it
    with st.container(key=f"{prefix}_form"):
        c1, c2 = st.columns(2)
        dependent = c1.selectbox("Subject that depends on something", names, index=None, key=f"{prefix}_dependent",
                                 accept_new_options=True, placeholder="Choose a subject or type a new one",
                                 help="For example Inventory Application. A new subject is created when you save.")
        upstream = c2.selectbox("Subject it depends on", names, index=None, key=f"{prefix}_upstream",
                                placeholder="Choose a subject MemoryMesh knows",
                                help="Only subjects already in memory can be chosen, so the link always "
                                     "points at something that can change.")
        kinds = list(DEPENDENCY_ATTRIBUTES)
        kind = st.segmented_control("What it relies on", kinds, default=kinds[0], required=True,
                                    format_func=marked(f"{prefix}_kind", _relies_on, kinds[0]), key=f"{prefix}_kind")
        scope = st.segmented_control("Environment", list(dependency_form.SCOPES), default="general", required=True,
                                     format_func=marked(f"{prefix}_scope", _scope_label, "general"),
                                     key=f"{prefix}_scope")
        explanation = st.text_area("Why (optional)", height=90, max_chars=MAX_NOTE_CHARS, value="",
                                   key=f"{prefix}_explanation",
                                   placeholder="Optional. For example: its ORM pins the Python version.",
                                   help="Kept with the link as its evidence. Words such as 'I think' or "
                                        "'correction' here are read like any note; the subject names are not.")
        st.caption("ABOUT THIS LINK")
        c3, c4, c5 = st.columns(3)
        source = c3.text_input("Who said it?", value="Me", key=f"{prefix}_source",
                               help="The person or system this came from.")
        trust = c4.selectbox("How far to trust them", TRUST_LEVELS, key=f"{prefix}_trust",
                             help="Used only the first time a source name is seen.")
        received = c5.date_input("Received on", value=date.today(), key=f"{prefix}_received")
        submitted = st.button("See what this link would do", type="primary", icon=":material/compare_arrows:",
                              key=f"{prefix}_submit")
    if source.strip() in sources:
        st.caption(f"*{ui.plain(source.strip())}* is a source MemoryMesh already knows, trusted as "
                   f"**{sources[source.strip()]}**.")
    if submitted:
        keys = _keys(prefix)
        if _held_elsewhere(prefix):
            return
        for key in ("result", "preview", "link", "attempt"):
            st.session_state.pop(keys[key], None)
        check = dependency_form.check(conn, dependent, upstream, kind, scope, explanation)
        if not check.ok:
            st.session_state[keys["message"]] = (
                "error", "Nothing was previewed:\n\n" + "\n".join(f"- {ui.plain(e)}" for e in check.errors))
            return
        observed = received.isoformat() + "T" + datetime.now().strftime("%H:%M:%S")
        with st.spinner(f"Trying it on a disposable copy of {_copy_of(state.current_store())}..."):
            result = preview(conn, check.text, source.strip() or "Me", trust, observed_at=observed,
                             claims=[check.claim], signal_text=check.signal_text)
        _register(prefix, state.current_store(), result)
        st.session_state[keys["link"]] = {"dependent": check.claim["entity"], "upstream": check.claim["value"],
                                          "attribute": check.claim["attribute"], "scope": check.claim["scope"],
                                          "notes": list(check.notes)}


def _link_block(link: dict) -> None:
    """The link being previewed, what it does and does not do, and dependency_form's notes."""
    dependent, upstream = ui.plain(link["dependent"]), ui.plain(link["upstream"])
    what = _relies_on(link["attribute"])
    where = "" if link["scope"] == "general" else f" in *{ui.plain(link['scope'])}*"
    with st.container(border=True):
        st.caption("THE LINK")
        st.markdown(f"**{dependent}** depends on **{upstream}**'s {what}{where}.")
        st.markdown(f"When {upstream}'s {what} changes, {dependent}'s *other* current facts that were recorded "
                    "before the change are marked **Needs revalidation** (an orange outline in Connections). "
                    "The link itself is never marked, so a subject whose only fact is this link shows no orange "
                    "marker.")
        for note in link["notes"]:
            st.info(ui.plain(note), icon=":material/info:")


def _current_values(conn, entity, attribute, scope) -> list:
    return conn.execute(db.MEMORY_SELECT + " WHERE e.name = ? AND m.attribute = ? AND m.scope = ? "
                        "AND m.status = 'active' ORDER BY m.id", (entity, attribute, scope)).fetchall()


def _value_block(r, note: str = "") -> None:
    """One memory as a large value with its status and period, for the before/after columns."""
    st.markdown(f"### {ui.plain(r['value'])}")
    st.caption(f"{ui.status_pill(r['status'])} M{r['id']}{note} · {ui.valid_period(r)}")


def _decision_card(conn, d, result, detailed: bool) -> None:
    same = lambda c: (c.entity, c.attribute, c.scope) == (d.entity, d.attribute, d.scope)
    with st.container(border=True):
        scope = f" · *{ui.plain(d.scope)}*" if d.scope != "general" else ""
        st.caption(f"{ui.plain(d.entity.upper())} · {attribute_label(d.attribute).upper()}{scope}")
        st.markdown(f"#### {DECISION_PREVIEW_PHRASES.get(d.decision, d.decision)}")
        st.markdown(f"{ui.decision_badge(d.decision, d.sub_type)}  :gray[{ui.plain(d.explanation)}]")

        now, arrow, after = st.columns([5, 1, 5], gap="small", vertical_alignment="top")
        with now:
            st.caption("NOW")
            before = _current_values(conn, d.entity, d.attribute, d.scope)
            for r in before:
                _value_block(r)
            if not before:
                st.markdown(":gray[*Nothing is known yet.*]")
        arrow.space("medium")
        arrow.markdown("## :gray[:material/arrow_forward:]")
        with after:
            st.caption("AFTER YOU CONFIRM")
            new = next((m for m in result.new_memories if m["id"] == d.memory_id), None)
            if new is not None:
                _value_block(new, " (new)")
            for c in result.changed_memories:
                if same(c):
                    _value_block({**c.after, "id": c.memory_id, "value": c.value})
            if new is None and not any(same(c) for c in result.changed_memories):
                st.markdown(":gray[*Nothing changes. The text is kept as supporting evidence.*]")

        if d.related_memory_id is not None:
            related = db.get_memory(conn, d.related_memory_id)
            if related is not None:
                st.caption(f"Compared with M{related['id']} ({ui.plain(related['value'])}, {related['status']}).")
        else:
            st.caption("No existing memory was compared with this claim.")

        if detailed:
            changes = [c for c in result.changed_memories if same(c)]
            if changes:
                st.markdown("##### Historical consequences")
                st.caption("Every stored field that would change, exactly as it would be written.")
                st.dataframe(pd.DataFrame([
                    {"Memory": f"M{c.memory_id}", "Value": c.value, "Field": FIELD_LABELS.get(f, f),
                     "Before": _show(c.before[f]), "After": _show(c.after[f])}
                    for c in changes for f in c.changed_fields]),
                    hide_index=True, alt="Fields of existing memories that would change")


def preview_panel(prefix: str, detailed: bool = False) -> None:
    """The held preview (if any) with Confirm and Discard, plus the last commit result and messages."""
    keys = _keys(prefix)
    _wait_for_save(prefix)
    if _in_flight(prefix) is not None:         # still saving after the wait: say so, never guess
        st.info("Your confirmation is still being saved. Reload the page in a moment to see the result.",
                icon=":material/hourglass_top:")
        return
    message = st.session_state.pop(keys["message"], None)
    if message:
        getattr(st, message[0])(message[1])

    committed = st.session_state.get(keys["result"])
    if committed:
        result, report = committed
        with st.container(border=True):
            st.success("Saved to memory.", icon=":material/task_alt:")
            for o in report.outcomes:
                st.markdown(f"**{ui.plain(o.claim.entity)}** · {attribute_label(o.claim.attribute)} · "
                            f"*{ui.plain(o.claim.scope)}* = "
                            f"**{ui.plain(o.claim.value)}** {DECISION_PHRASES.get(o.decision.decision, '')}.  "
                            f"{ui.decision_badge(o.decision.decision, o.decision.sub_type)} M{o.memory_id}")
            saved = [(o.decision.decision, o.decision.sub_type) for o in report.outcomes]
            if saved != [(d.decision, d.sub_type) for d in result.decisions]:
                st.warning("The saved decisions differ from the preview.", icon=":material/warning:")
            with st.container(horizontal=True):
                # Only pages of the workspace being shown: a link to another workspace's page would fail
                if result.method == "structured" and navigation.available("app_pages/graph.py"):
                    st.page_link("app_pages/graph.py", label="See it in Connections", icon=":material/hub:")
                if navigation.available("app_pages/timeline.py"):
                    st.page_link("app_pages/timeline.py", label="See how it changed", icon=":material/timeline:")
                if navigation.available("app_pages/library.py"):
                    st.page_link("app_pages/library.py", label="Open your archive", icon=":material/local_library:")

    held = st.session_state.get(keys["preview"])
    if not held:
        return
    store, result = held
    if store != state.current_store():
        st.info(f"You have an unsaved preview for **{store}**. Switch back to it to confirm, or discard it. "
                "Discarding saves nothing.")
        st.button(f"Discard the {store} preview", key=f"{prefix}_cancel_other", icon=":material/close:",
                  on_click=_cancel, args=(prefix,))
        return

    conn = state.conn()
    st.space("small")
    st.caption("PREVIEW")
    st.markdown("## What would *change*")
    where = _copy_of(store)
    st.caption(f"Not saved yet. MemoryMesh ran its real engine on a disposable copy of {where}, so {where} "
               f"has not changed. Extracted with: "
               f"**{ui.EXTRACTION_LABELS.get(result.method, result.method)}**.")
    if result.warning:
        st.warning(result.warning, icon=":material/warning:")
    if result.status != "ok":
        st.error(f"Nothing would be saved. {result.error}", icon=":material/error:")
        st.button("Dismiss", key=f"{prefix}_dismiss", on_click=_cancel, args=(prefix,))
        return
    for d in result.decisions:
        _decision_card(conn, d, result, detailed)
    link = st.session_state.get(keys["link"])
    if link:
        _link_block(link)
    affected = result.affected_memory_ids
    st.caption("Existing memories affected: " + (", ".join(f"M{i}" for i in affected) if affected else "none")
               + " · IDs of new memories are provisional until saved.")
    if result.review_required:
        st.info("At least one claim would be held for review: it is saved as pending and you decide in "
                "**Things to review**. Nothing current changes until then.", icon=":material/rate_review:")
    with st.container(horizontal=True):
        st.button("Confirm and save", key=f"{prefix}_confirm", type="primary", icon=":material/check:",
                  on_click=_confirm, args=(prefix,))
        st.button("Discard", key=f"{prefix}_cancel", icon=":material/close:", on_click=_cancel, args=(prefix,))
