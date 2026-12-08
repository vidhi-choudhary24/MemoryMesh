"""'Still true': confirming, on the Impact & revalidation page, that a memory flagged for revalidation is still
correct (Stage 4D-2). Presentation only: every check, the save and the result come from
memorymesh.revalidation (Stage 4D-1). Nothing here decides eligibility, trust, timing or the decision.

Workflow, one memory at a time:
  1. "Still true" on a flagged memory's card opens a short form: who confirms it, the trust level for a source
     MemoryMesh has not seen, and how they know (the explanation).
  2. "Check" calls prepare_still_true() on the shared read connection. It writes nothing; a refusal is shown
     with the backend's message. While a checked confirmation is held, the form is locked so what is shown is
     exactly what will be saved ("Edit" discards it).
  3. "Confirm still true" runs in a button callback: the held confirmation is claimed (a second click, or a
     second run of the callback, finds it claimed and cannot save twice), then commit_still_true() saves it
     inside state.write_connection() (the app's write lock and a dedicated connection, held only for the save,
     never while someone types). The outcome is shown as the backend reports it; success only for a committed
     confirmation.
The page then reruns with a fresh dependency trace.

Rapid clicks. Two things Streamlit does matter here:
  * Every st.session_state read or write is a point where Streamlit may stop a callback because another run
    is waiting (a further click); the rest of the callback is then skipped.
  * With fast reruns (the default), a further click starts the next run at once, in a new thread, while the
    stopped one carries on until it next touches Streamlit. So the save can still be running in the old
    thread while the new run draws the page.
Hence the attempt's _Result is created at Check, travels inside the held confirmation and is registered in
session state then; _confirm claims it under its own lock and, from the claim to the end of the save, does not
touch session state; the outcome is stored on the _Result by plain assignment and its `finished` event set on
every path. The page calls wait_for_save() before it traces, so the trace and the banner come after the save
even when they are drawn by the new run; settle() then applies what follows from the outcome (closing the
form, the refusal note) on whichever run comes first.

All session state used here starts with state.ACTION_STATE_PREFIX, so a workspace switch clears it.
"""
import functools
import threading
from typing import Optional

import streamlit as st

from memorymesh import confidence
from memorymesh import revalidation as rv
from memorymesh.normalize import attribute_label

from . import components as ui
from . import state

PREFIX = state.ACTION_STATE_PREFIX + "still_true:"
OPEN_KEY = PREFIX + "open"            # the memory whose form is open
HELD_KEY = PREFIX + "held"            # (store, memory id, StillTruePreview, _Result) after a successful check
OUTCOME_KEY = PREFIX + "outcome"      # _Result of the last checked confirmation (shown once it has been saved)
REFUSAL_KEY = PREFIX + "refusal"      # (memory id, status, message) of the last refused check

SAVE_WAIT_SECONDS = 30                # how long a page run waits for a save still running in another thread

TRUST_HELP = ("Used only for a source MemoryMesh has not seen: it is created with this level. A source it "
              "already knows keeps its stored level, and an unverified source cannot confirm a memory.")

STATUS_TITLES = {
    rv.NOT_ELIGIBLE: "Not eligible: nothing was saved",
    rv.UNTRUSTED_SOURCE: "Source cannot confirm this: nothing was saved",
    rv.INVALID_EXPLANATION: "Explanation not accepted: nothing was saved",
    rv.STALE: "Memory changed since the check: nothing was saved",
    rv.UNEXPECTED_DECISION: "Not confirmed: nothing was saved",
    rv.FAILED: "Database error: nothing was saved",
}


def key(memory_id: int, name: str) -> str:
    return f"{PREFIX}{memory_id}:{name}"


def _store() -> str:
    return state.current_store()


def _clear_form(memory_id: int) -> None:
    for name in ("source", "trust", "explanation"):
        st.session_state.pop(key(memory_id, name), None)


class _Result:
    """One checked confirmation's attempt to save. Created at Check and shared by every run and thread that
    sees the held confirmation. Only plain attributes and its own lock are used while saving: no session state."""

    def __init__(self, store: str, summary: dict):
        self.store, self.summary = store, summary
        self._claim = threading.Lock()
        self.claimed = False                                  # a confirm click took it (at most once)
        self.outcome: Optional[rv.StillTrueOutcome] = None    # set when the save returns
        self.finished = threading.Event()                     # set once claimed and the save is over
        self.settled = False                                  # the form has been closed / the refusal noted

    def claim(self) -> bool:
        with self._claim:
            if self.claimed:
                return False
            self.claimed = True
            return True


def _settle(result: "_Result") -> None:
    """What follows from a finished attempt: success closes the form, a refusal is noted on it. Safe to repeat
    (a run stopped by a further click leaves it to the next run)."""
    if result.settled or result.outcome is None:
        return
    memory_id = result.summary["memory_id"]
    held = st.session_state.get(HELD_KEY)
    if held is not None and held[3] is result:
        st.session_state.pop(HELD_KEY, None)
    if result.outcome.ok:
        if st.session_state.get(OPEN_KEY) == memory_id:
            st.session_state.pop(OPEN_KEY, None)
        _clear_form(memory_id)
    else:
        st.session_state[REFUSAL_KEY] = (memory_id, result.outcome.status, result.outcome.message)
    result.settled = True


def wait_for_save(timeout: Optional[float] = None) -> None:
    """Called by the page before it traces: if a confirmation is being saved (in a run a further click stopped),
    wait for it (at most SAVE_WAIT_SECONDS), so this run's trace and banner come after the save."""
    result = st.session_state.get(OUTCOME_KEY)
    if isinstance(result, _Result) and result.claimed:
        result.finished.wait(SAVE_WAIT_SECONDS if timeout is None else timeout)


def _save(result: "_Result", store: str, memory_id: int, prepared, same_store: bool) -> None:
    """Everything between the claim and the end of the save. Touches no session state (nothing here can be
    stopped by a further click), and always sets result.finished."""
    try:
        if not same_store:
            outcome = rv.StillTrueOutcome(rv.STALE, "This confirmation was checked on another database. Nothing "
                                                    "was saved; check it again.", memory_id=memory_id)
        else:
            try:
                outcome = rv.commit_still_true(functools.partial(state.write_connection, store), prepared)
            except state.WorkspaceConfigError as exc:
                outcome = rv.StillTrueOutcome(rv.FAILED, f"Nothing was saved: {exc}", memory_id=memory_id)
        result.outcome = outcome                   # plain assignment: cannot be interrupted
    finally:
        result.finished.set()


# ---------------- callbacks (they run before the next script run) ----------------

def _open(memory_id: int) -> None:
    for k in (HELD_KEY, REFUSAL_KEY, OUTCOME_KEY):
        st.session_state.pop(k, None)
    st.session_state[OPEN_KEY] = memory_id


def _close(memory_id: int) -> None:
    for k in (OPEN_KEY, HELD_KEY, REFUSAL_KEY):
        st.session_state.pop(k, None)
    _clear_form(memory_id)


def _edit() -> None:
    st.session_state.pop(HELD_KEY, None)


def _check(memory_id: int) -> None:
    """Check and preview the confirmation (reads only). The inputs are passed to the backend unchanged."""
    st.session_state.pop(HELD_KEY, None)
    st.session_state.pop(REFUSAL_KEY, None)
    st.session_state.pop(OUTCOME_KEY, None)
    source = st.session_state.get(key(memory_id, "source"), "")
    trust = st.session_state.get(key(memory_id, "trust"))
    explanation = st.session_state.get(key(memory_id, "explanation"), "")
    try:
        prepared = rv.prepare_still_true(state.conn(), memory_id, source, explanation, trust)
    except rv.StillTrueRefused as exc:
        st.session_state[REFUSAL_KEY] = (memory_id, exc.status, exc.message)
        return
    except state.WorkspaceConfigError as exc:
        st.session_state[REFUSAL_KEY] = (memory_id, rv.FAILED, f"Nothing was checked: {exc}")
        return
    store = _store()
    result = _Result(store, {"memory_id": memory_id, "entity": prepared.entity, "attribute": prepared.attribute,
                             "value": prepared.value, "scope": prepared.scope})
    st.session_state[OUTCOME_KEY] = result          # registered first: never a held confirmation without it
    st.session_state[HELD_KEY] = (store, memory_id, prepared, result)


def _confirm() -> None:
    """Save the held confirmation, once. Session state is read first; the confirmation is then claimed and,
    with no session-state access until the save is over, saved and its outcome put on its _Result."""
    held = st.session_state.get(HELD_KEY)
    if held is None:
        return
    store, memory_id, prepared, result = held
    same_store = store == _store() and store == state.DEPENDENCY_WORKSPACE
    if st.session_state.get(OUTCOME_KEY) is not result:
        st.session_state[OUTCOME_KEY] = result
    if not result.claim():                         # the last step before the save; a further click stops here
        return
    _save(result, store, memory_id, prepared, same_store)
    _settle(result)


def _dismiss() -> None:
    st.session_state.pop(OUTCOME_KEY, None)


# ---------------- what is drawn ----------------

def _what(summary_or_prepared) -> str:
    s = summary_or_prepared
    get = (lambda k: s[k]) if isinstance(s, dict) else (lambda k: getattr(s, k))
    where = "" if get("scope") == "general" else f" ({ui.plain(get('scope'))})"
    return (f"**{ui.plain(get('entity'))}** · {attribute_label(get('attribute'))}{where}: "
            f"**{ui.plain(get('value'))}** · M{get('memory_id')}")


def _support(label: Optional[str]) -> str:
    return ui.support_badge(label) if label in confidence.LABELS else ":gray-badge[No label]"


def outcome_banner(flagged_ids: list) -> None:
    """The result of the last confirmation attempt, as the backend reported it. `flagged_ids` is this run's
    fresh trace, shown alongside so the page and the result can be compared."""
    result = st.session_state.get(OUTCOME_KEY)
    if not isinstance(result, _Result) or not result.claimed or result.store != _store():
        return                                     # nothing confirmed yet (a checked one waits for its click)
    if not result.finished.is_set():               # still saving after wait_for_save(): say so, never guess
        st.info("The confirmation is still being saved. Reload the page in a moment to see the result.",
                title="Saving…", icon=":material/hourglass_top:")
        return
    if result.outcome is None:                     # the save raised: Streamlit shows that error in its run
        return
    _settle(result)                                # if a further click stopped the callback before it could
    summary, outcome = result.summary, result.outcome
    memory_id = summary["memory_id"]
    if outcome.ok and outcome.saved:
        details = (f"{_what(summary)}\n\n"
                   f"- **Confirmed by:** {ui.plain(outcome.source)} ({ui.plain(outcome.trust)}) on "
                   f"{ui.plain(str(outcome.confirmed_at).replace('T', ' '))}\n"
                   f"- **Explanation:** *“{ui.plain(outcome.explanation)}”*\n"
                   f"- **Recorded as:** {ui.plain(outcome.decision)} (new evidence on M{memory_id}; the memory "
                   f"itself is unchanged)\n"
                   f"- **Support now:** {_support(outcome.support_label)}")
        now_flagged = memory_id in flagged_ids
        if outcome.still_flagged:
            reasons = "\n".join(f"  - {ui.plain(r)}" for r in outcome.remaining_reasons)
            st.warning(f"{details}\n- **Still needs revalidation.** The confirmation was saved, but a fresh "
                       f"dependency trace still flags M{memory_id}:\n{reasons}",
                       title=f"Saved, but M{memory_id} still needs revalidation", icon=":material/warning:")
        elif now_flagged:
            st.warning(f"{details}\n- A fresh trace right after the save found M{memory_id} no longer flagged, "
                       "but it is flagged again now (something changed since): see its card below.",
                       title=f"Confirmed, but M{memory_id} is flagged again", icon=":material/warning:")
        else:
            st.success(f"{details}\n- **Revalidation:** a fresh dependency trace confirms M{memory_id} no "
                       "longer needs revalidation.",
                       title=f"Confirmed: M{memory_id} is still true", icon=":material/task_alt:")
    else:
        title = STATUS_TITLES.get(outcome.status, "Not confirmed")
        if outcome.saved:          # never expected: the backend rolls back every unsuccessful save
            title = f"Not confirmed ({ui.plain(outcome.status)})"
        st.error(f"{_what(summary)}\n\n{ui.plain(outcome.message)}", title=title, icon=":material/error:")
    st.button("Dismiss", key=PREFIX + "dismiss", icon=":material/close:", on_click=_dismiss)


def _known_trust(conn, name: str) -> Optional[str]:
    row = conn.execute("SELECT trust_level FROM sources WHERE name = ?", (name.strip(),)).fetchone()
    return row["trust_level"] if row else None


def action(conn, memory_id: int) -> None:
    """The 'Still true' control on one flagged memory's card."""
    if st.session_state.get(OPEN_KEY) != memory_id:
        st.button("Still true…", key=key(memory_id, "open"), icon=":material/task_alt:",
                  on_click=_open, args=(memory_id,),
                  help="Confirm that this value is still correct. You will see what would be saved first.")
        return
    held = st.session_state.get(HELD_KEY)
    held = held if held and held[0] == _store() and held[1] == memory_id and not held[3].claimed else None
    locked = held is not None
    with st.container(border=True, key=key(memory_id, "form")):
        st.caption("CONFIRM IT IS STILL TRUE")
        with st.container(horizontal=True, vertical_alignment="bottom"):
            source = st.text_input("Who confirms it?", key=key(memory_id, "source"), disabled=locked,
                                   placeholder="For example Ops Wiki",
                                   help="The person or system that checked it.")
            st.segmented_control("Trust level for a new source", list(rv.TRUSTED_LEVELS), default=None,
                                 key=key(memory_id, "trust"), disabled=locked, help=TRUST_HELP)
        known = _known_trust(conn, source) if source.strip() else None
        if known:
            st.caption(f"*{ui.plain(source.strip())}* is a source MemoryMesh already knows, trusted as **{known}**."
                       + (" An unverified source cannot confirm a memory." if known not in rv.TRUSTED_LEVELS
                          else " That level is kept."))
        st.text_area("How do you know it is still true?", key=key(memory_id, "explanation"), disabled=locked,
                     height=80, max_chars=rv.MAX_EXPLANATION_CHARS,
                     placeholder="For example: I checked the deployment configuration today and it still uses it.",
                     help="Required. Say what you checked. Uncertain wording ('I think', 'probably') or wording "
                          "that says it changed is not accepted: then it is not a confirmation.")
        refusal = st.session_state.get(REFUSAL_KEY)
        if refusal and refusal[0] == memory_id:
            st.error(ui.plain(refusal[2]), title=STATUS_TITLES.get(refusal[1], "Not confirmed"),
                     icon=":material/error:")
        if not locked:
            with st.container(horizontal=True):
                st.button("Check", key=key(memory_id, "check"), type="primary", icon=":material/fact_check:",
                          on_click=_check, args=(memory_id,),
                          help="Checks the confirmation and shows what would be saved. Nothing is saved yet.")
                st.button("Cancel", key=key(memory_id, "cancel"), on_click=_close, args=(memory_id,))
            return
        p = held[2]
        st.info(f"{_what(p)}\n\n"
                f"- **Source:** {ui.plain(p.source)} ({ui.plain(p.trust)})"
                f"{' · a new source, created with this level' if p.new_source else ''}\n"
                f"- **Explanation:** *“{ui.plain(p.explanation)}”*\n"
                f"- **What will be recorded:** {ui.plain(p.decision)}: new evidence on M{p.memory_id}; the value "
                "is not changed\n"
                f"- **Answers:** {len(p.reasons)} {'reason' if len(p.reasons) == 1 else 'reasons'} for "
                "revalidation\n"
                "- **Time:** the moment you confirm",
                title="Ready to confirm", icon=":material/fact_check:")
        with st.container(horizontal=True):
            st.button("Confirm still true", key=key(memory_id, "confirm"), type="primary",
                      icon=":material/task_alt:", on_click=_confirm)
            st.button("Edit", key=key(memory_id, "edit"), icon=":material/edit:", on_click=_edit)
            st.button("Cancel", key=key(memory_id, "cancel"), on_click=_close, args=(memory_id,))
