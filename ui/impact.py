"""The preview -> confirm / discard workflow, shared by "Add something to remember" and
"See what will change" (the impact preview).

A preview is kept in session state together with the database it was made on. Confirm runs
preview.commit(), which refuses a stale preview; the preview is removed from session state before
committing, so a second click can never save twice.
"""
import sqlite3
from datetime import date, datetime

import pandas as pd
import streamlit as st

from memorymesh import config, db
from memorymesh.memory import MAX_NOTE_CHARS
from memorymesh.normalize import attribute_label
from memorymesh.preview import StalePreview, commit, preview

from . import components as ui
from . import state
from .theme import DECISION_PHRASES, DECISION_PREVIEW_PHRASES

FIELD_LABELS = {"status": "status", "value": "value", "scope": "scope", "valid_from": "valid from",
                "valid_from_approx": "start date estimated", "valid_to": "valid to",
                "superseded_at": "stopped being believed"}


def _keys(prefix: str) -> dict:
    return {k: f"{prefix}_{k}" for k in ("preview", "result", "message")}


def _show(value) -> str:
    if value is None:
        return "—"
    return {0: "no", 1: "yes"}.get(value, str(value)) if isinstance(value, int) else str(value)


# ---------------- actions (button callbacks: they run before the next script run) ----------------

def _confirm(prefix: str) -> None:
    keys = _keys(prefix)
    held = st.session_state.pop(keys["preview"], None)       # removed first: a second click finds nothing
    if held is None:
        return
    store, result = held
    if store != state.current_store():
        st.session_state[keys["message"]] = ("error", "This preview was made on another database. "
                                                      "Nothing was saved; preview again.")
        return
    try:
        report = commit(state.conn(), result)
    except StalePreview as exc:
        st.session_state[keys["message"]] = ("error", f"Nothing was saved. {exc}")
        return
    except (sqlite3.Error, ValueError) as exc:
        # The memory changes run in one transaction, which SQLite rolls back when it fails
        st.session_state[keys["message"]] = ("error", _not_saved(str(exc)))
        return
    if report.error or not report.outcomes:
        # ingest() reports a failed extraction without raising: never show it as saved
        st.session_state[keys["message"]] = ("error", _not_saved(report.error or "no facts were found"))
        return
    st.session_state[keys["result"]] = (result, report)


def _not_saved(reason: str) -> str:
    # ingest() stores the text itself first, so after a failure the note may be on record (marked as
    # failed): say exactly what was and was not kept
    return (f"No memory was saved: {reason.rstrip('. ')}. The note itself may have been recorded (marked as "
            "failed), but no fact from it was stored and your memories are unchanged. Preview again to retry.")


def _cancel(prefix: str) -> None:
    st.session_state.pop(_keys(prefix)["preview"], None)
    st.session_state[_keys(prefix)["message"]] = ("info", "Preview discarded. Nothing was saved.")


# ---------------- rendering ----------------

def input_form(prefix: str, submit_label: str = "See what will change") -> None:
    """The writing form. Submitting runs a preview only; nothing is saved."""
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
        st.session_state.pop(keys["result"], None)
        observed = received.isoformat() + "T" + datetime.now().strftime("%H:%M:%S")
        with st.spinner("Trying it on a disposable copy of your memory..."):
            result = preview(conn, text, source, trust, observed_at=observed, mode=mode)
        st.session_state[keys["preview"]] = (state.current_store(), result)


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
                st.page_link("app_pages/timeline.py", label="See how it changed", icon=":material/timeline:")
                st.page_link("app_pages/library.py", label="Open your archive", icon=":material/local_library:")

    held = st.session_state.get(keys["preview"])
    if not held:
        return
    store, result = held
    if store != state.current_store():
        st.info(f"You have an unsaved preview for **{store}**. Switch back to it to confirm, or cancel it.")
        st.button("Cancel that preview", key=f"{prefix}_cancel_other", on_click=_cancel, args=(prefix,))
        return

    conn = state.conn()
    st.space("small")
    st.caption("PREVIEW")
    st.markdown("## What would *change*")
    st.caption(f"Not saved yet. MemoryMesh ran its real engine on a disposable copy of {store.lower()}; "
               f"your memory has not changed. Extracted with: **{result.method}**.")
    if result.warning:
        st.warning(result.warning, icon=":material/warning:")
    if result.status != "ok":
        st.error(f"Nothing would be saved. {result.error}", icon=":material/error:")
        st.button("Dismiss", key=f"{prefix}_dismiss", on_click=_cancel, args=(prefix,))
        return
    for d in result.decisions:
        _decision_card(conn, d, result, detailed)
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
