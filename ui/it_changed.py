"""'It changed': recording, on the Impact & revalidation page, that a current memory's value has changed
(Stage 4D-3). Presentation only: every check, the forecast, the save and the result come from
memorymesh.it_changed. Nothing here decides eligibility, trust, dates or the decision.

Two places open the same form, one at a time:
  * "It changed…" on a flagged memory's card (place 'card'), beside "Still true…";
  * "Report a change" in the side column (place 'picker'): any current memory that can change, including an
    upstream value that is never flagged itself (Server Orion's Python version).
Workflow: the form asks for the new value, when it changed (optional), who reports it and how they know.
"Check" calls prepare_it_changed() on the shared read connection (it writes nothing) and shows the change and its
forecast: which memories will start needing revalidation, get another reason, have their reasons change, no
longer need it, or stay as they are. The form is then locked ("Edit" discards the check). "Confirm change" saves
it with commit_it_changed() inside state.write_connection(); the banner shows the actual result, compared by the
same rules with the forecast.

There is no trust choice: an existing source keeps its stored trust (an unverified one is refused), and a new one
is recorded as 'normal', a named source that has not been independently verified.

Still True and It changed never show two forms for one memory: on a card only one of the two is drawn while
either is open; opening It changed closes Still True's form for that memory unless its confirmation is being
saved (then It changed waits), and an It changed form whose memory gets a Still True form is closed. The two
keep separate held checks and banners. Still True's state is read through its OPEN_KEY, HELD_KEY and
REFUSAL_KEY (ui/still_true.py is not changed).

Rapid clicks: the Stage 4D-2 / 4D-2A pattern. The attempt's _Result is created at Check and registered before
the held change; _confirm claims it under its own lock and, from the claim to the end of the save, does not
touch session state; the outcome is a plain assignment and `finished` is set on every path. The page calls
wait_for_save() before it traces.

All session state used here starts with state.ACTION_STATE_PREFIX, so a workspace switch clears it; a held
change also carries its store, and is saved only if that is still the Dependency workspace being shown.
"""
import functools
import threading
from datetime import date
from typing import Optional

import streamlit as st

from memorymesh import it_changed as ic
from memorymesh.normalize import attribute_label

from . import components as ui
from . import state
from . import still_true

PREFIX = state.ACTION_STATE_PREFIX + "it_changed:"
OPEN_KEY = PREFIX + "open"            # (place, memory id) of the open form
HELD_KEY = PREFIX + "held"            # (store, place, memory id, ChangePreview, _Result) after a successful check
OUTCOME_KEY = PREFIX + "outcome"      # _Result of the last checked change (shown once it has been saved)
REFUSAL_KEY = PREFIX + "refusal"      # (place, memory id, status, message) of the last refused check
NOTICE_KEY = PREFIX + "notice"        # (place, memory id, message): why the form could not open
PICK_KEY = PREFIX + "pick"            # the memory chosen under "Report a change"

CARD, PICKER = "card", "picker"
SAVE_WAIT_SECONDS = 30                # how long a page run waits for a save still running in another thread
UNKNOWN = "unknown"                   # UI only: the save raised, so whether it was saved is not known

TRUST_WORDS = {"verified": "verified", "normal": "normal: a named source, not independently verified"}

STATUS_TITLES = {
    ic.NOT_ELIGIBLE: "Cannot be changed here: nothing was saved",
    ic.UNTRUSTED_SOURCE: "Source not accepted: nothing was saved",
    ic.INVALID_VALUE: "New value not accepted: nothing was saved",
    ic.INVALID_DATE: "Date not accepted: nothing was saved",
    ic.INVALID_EXPLANATION: "Explanation not accepted: nothing was saved",
    ic.STALE: "Memory changed since the check: nothing was saved",
    ic.UNEXPECTED_DECISION: "Not recorded: nothing was saved",
    ic.FAILED: "Database error: nothing was saved",
    UNKNOWN: "The save stopped unexpectedly",
}

PREDICTED = {ic.NEW: "Will start needing revalidation", ic.ANOTHER_REASON: "Will get another reason",
             ic.REASON_CHANGED: "Their reasons will change", ic.CLEARED: "Will no longer need revalidation",
             ic.UNCHANGED: "Stay flagged as before"}
ACTUAL = {ic.NEW: "Now need revalidation", ic.ANOTHER_REASON: "Got another reason",
          ic.REASON_CHANGED: "Their reasons changed", ic.CLEARED: "No longer need revalidation",
          ic.UNCHANGED: "Still flagged as before"}


def key(place: str, memory_id: int, name: str) -> str:
    return f"{PREFIX}{place}:{memory_id}:{name}"


def _store() -> str:
    return state.current_store()


def _clear_form(place: str, memory_id: int) -> None:
    for name in ("value", "date", "source", "explanation"):
        st.session_state.pop(key(place, memory_id, name), None)


class _Result:
    """One checked change's attempt to save. Created at Check and shared by every run and thread that sees the
    held change. Only plain attributes and its own lock are used while saving: no session state."""

    def __init__(self, store: str, place: str, summary: dict):
        self.store, self.place, self.summary = store, place, summary
        self._claim = threading.Lock()
        self.claimed = False                                  # a confirm click took it (at most once)
        self.outcome: Optional[ic.ItChangedOutcome] = None    # set when the save returns (or raises)
        self.finished = threading.Event()                     # set once claimed and the save is over
        self.settled = False                                  # the form has been closed / the refusal noted

    def claim(self) -> bool:
        with self._claim:
            if self.claimed:
                return False
            self.claimed = True
            return True

    @property
    def saving(self) -> bool:
        return self.claimed and not self.finished.is_set()


def _settle(result: "_Result") -> None:
    """What follows from a finished attempt: success closes the form, a refusal is noted on it. Safe to repeat."""
    if result.settled or result.outcome is None:
        return
    place, memory_id = result.place, result.summary["memory_id"]
    held = st.session_state.get(HELD_KEY)
    if held is not None and held[4] is result:
        st.session_state.pop(HELD_KEY, None)
    if result.outcome.ok:
        if st.session_state.get(OPEN_KEY) == (place, memory_id):
            st.session_state.pop(OPEN_KEY, None)
        _clear_form(place, memory_id)
    else:
        st.session_state[REFUSAL_KEY] = (place, memory_id, result.outcome.status, result.outcome.message)
    result.settled = True


def wait_for_save(timeout: Optional[float] = None) -> None:
    """Called by the page before it traces: if a change is being saved (in a run a further click stopped), wait
    for it (at most SAVE_WAIT_SECONDS), so this run's trace and banner come after the save."""
    result = st.session_state.get(OUTCOME_KEY)
    if isinstance(result, _Result) and result.claimed:
        result.finished.wait(SAVE_WAIT_SECONDS if timeout is None else timeout)


def _save(result: "_Result", store: str, memory_id: int, prepared, same_store: bool) -> None:
    """Everything between the claim and the end of the save. Touches no session state, and always sets
    result.finished."""
    try:
        if not same_store:
            outcome = ic.ItChangedOutcome(ic.STALE, "This change was checked on another database. Nothing was "
                                                    "saved; check it again.", memory_id=memory_id)
        else:
            try:
                outcome = ic.commit_it_changed(functools.partial(state.write_connection, store), prepared)
            except state.WorkspaceConfigError as exc:
                outcome = ic.ItChangedOutcome(ic.FAILED, f"Nothing was saved: {exc}", memory_id=memory_id)
        result.outcome = outcome                   # plain assignment: cannot be interrupted
    except BaseException as exc:
        result.outcome = ic.ItChangedOutcome(
            UNKNOWN, f"The save stopped with an unexpected error ({type(exc).__name__}). Whether anything was "
                     "saved is not known: check the memory's timeline before trying again.", memory_id=memory_id)
        raise
    finally:
        result.finished.set()


# ---------------- Still True's state (read; its form is closed only when nothing of it is being saved) ----------------

def _still_true_open(memory_id: int) -> bool:
    return st.session_state.get(still_true.OPEN_KEY) == memory_id


def _still_true_saving(memory_id: int) -> bool:
    held = st.session_state.get(still_true.HELD_KEY)
    return bool(held and held[1] == memory_id and held[3].claimed and not held[3].finished.is_set())


def _own_saving() -> bool:
    held = st.session_state.get(HELD_KEY)
    return bool(held and held[4].saving)


# ---------------- callbacks ----------------

def _open(place: str, memory_id) -> None:
    st.session_state.pop(NOTICE_KEY, None)
    if not isinstance(memory_id, int):
        return
    if _own_saving():
        st.session_state[NOTICE_KEY] = (place, memory_id, "A change is still being saved. Wait for its result.")
        return
    if _still_true_saving(memory_id):
        st.session_state[NOTICE_KEY] = (place, memory_id, f"A 'Still true' confirmation of M{memory_id} is being "
                                                          "saved. Wait for its result first.")
        return
    if _still_true_open(memory_id):                # one form per memory: close Still True's (nothing is saving)
        st.session_state.pop(still_true.OPEN_KEY, None)
        held = st.session_state.get(still_true.HELD_KEY)
        if held and held[1] == memory_id and not held[3].claimed:
            st.session_state.pop(still_true.HELD_KEY, None)
        refusal = st.session_state.get(still_true.REFUSAL_KEY)
        if refusal and refusal[0] == memory_id:
            st.session_state.pop(still_true.REFUSAL_KEY, None)
    previous = st.session_state.get(OPEN_KEY)
    for k in (HELD_KEY, REFUSAL_KEY, OUTCOME_KEY):
        st.session_state.pop(k, None)
    if previous:
        _clear_form(*previous)
    st.session_state[OPEN_KEY] = (place, memory_id)


def _close(place: str, memory_id: int) -> None:
    if _own_saving():                              # a confirmed change is being saved: keep it to show its result
        return
    for k in (OPEN_KEY, HELD_KEY, REFUSAL_KEY, NOTICE_KEY):
        st.session_state.pop(k, None)
    _clear_form(place, memory_id)


def _edit() -> None:
    held = st.session_state.get(HELD_KEY)
    if held is not None and not held[4].claimed:
        st.session_state.pop(HELD_KEY, None)


def _check(place: str, memory_id: int) -> None:
    """Check, preview and forecast the change (reads only). The inputs are passed to the backend unchanged."""
    if _own_saving():                              # never drop a change that is being saved, or its result
        return
    for k in (HELD_KEY, REFUSAL_KEY, OUTCOME_KEY):
        st.session_state.pop(k, None)
    value = st.session_state.get(key(place, memory_id, "value"), "")
    changed_on = st.session_state.get(key(place, memory_id, "date"))
    source = st.session_state.get(key(place, memory_id, "source"), "")
    explanation = st.session_state.get(key(place, memory_id, "explanation"), "")
    try:
        prepared = ic.prepare_it_changed(state.conn(), memory_id, value, source, explanation, changed_on)
    except ic.ItChangedRefused as exc:
        st.session_state[REFUSAL_KEY] = (place, memory_id, exc.status, exc.message)
        return
    except state.WorkspaceConfigError as exc:
        st.session_state[REFUSAL_KEY] = (place, memory_id, ic.FAILED, f"Nothing was checked: {exc}")
        return
    store = _store()
    result = _Result(store, place, {"memory_id": memory_id, "entity": prepared.entity,
                                    "attribute": prepared.attribute, "scope": prepared.scope,
                                    "old_value": prepared.old_value, "new_value": prepared.new_value})
    st.session_state[OUTCOME_KEY] = result          # registered first: never a held change without it
    st.session_state[HELD_KEY] = (store, place, memory_id, prepared, result)


def _confirm() -> None:
    """Save the held change, once. Session state is read first; the change is then claimed and, with no
    session-state access until the save is over, saved and its outcome put on its _Result."""
    held = st.session_state.get(HELD_KEY)
    if held is None:
        return
    store, place, memory_id, prepared, result = held
    same_store = store == _store() and store == state.DEPENDENCY_WORKSPACE
    if st.session_state.get(OUTCOME_KEY) is not result:
        st.session_state[OUTCOME_KEY] = result
    if not result.claim():                         # the last step before the save; a further click stops here
        return
    _save(result, store, memory_id, prepared, same_store)
    _settle(result)


def _dismiss() -> None:
    result = st.session_state.get(OUTCOME_KEY)
    if isinstance(result, _Result) and result.saving:
        return
    st.session_state.pop(OUTCOME_KEY, None)


# ---------------- what is drawn ----------------

def _where(scope: str) -> str:
    return "" if scope == "general" else f" ({ui.plain(scope)})"


def _what(s: dict) -> str:
    return (f"**{ui.plain(s['entity'])}** · {attribute_label(s['attribute'])}{_where(s['scope'])}: "
            f"**{ui.plain(s['old_value'])}** → **{ui.plain(s['new_value'])}** · M{s['memory_id']}")


def _flag_line(flag) -> str:
    links = ", ".join(f"M{i}" for i in flag.dependency_ids)
    change = (f"{ui.plain(flag.change_entity)}'s {attribute_label(flag.change_attribute)}"
              f"{_where(flag.change_scope)} [M{flag.change_memory_id}"
              f"{' → M' + str(flag.change_new_memory_id) if flag.change_new_memory_id else ''}]")
    hops = f"{flag.hops} hop{'s' if flag.hops != 1 else ''}"
    return f"{change} · {' → '.join(ui.plain(p) for p in flag.path)} · {hops} (links {links})"


def _memory_block(m, changed_id: int) -> str:
    lines = [f"**{ui.plain(m.entity)}** · {attribute_label(m.attribute)}{_where(m.scope)}: "
             f"{ui.plain(m.value)} · M{m.memory_id}"]
    if m.category == ic.CLEARED:
        why = ("the value being changed: it becomes history, so it is no longer checked"
               if m.memory_id == changed_id else "its reasons no longer apply")
        lines.append(f"  - no longer flagged: {why}")
        lines += [f"  - ~~{_flag_line(f)}~~" for f in m.removed]
    elif m.category == ic.UNCHANGED:
        lines += [f"  - {_flag_line(f)}" for f in m.kept]
    else:
        lines += [f"  - **+** {_flag_line(f)}" for f in m.added]
        lines += [f"  - **−** ~~{_flag_line(f)}~~" for f in m.removed]
        lines += [f"  - (kept) {_flag_line(f)}" for f in m.kept]
    return "\n".join(lines)


def impacts_view(impacts, changed_id: int, titles: dict) -> None:
    """The five categories of a comparison (forecast or actual), only those with memories in them."""
    if not impacts:
        st.markdown("No memory needs revalidation, before or after this change.")
        return
    for category in ic.CATEGORIES:
        items = [m for m in impacts if m.category == category]
        if not items:
            continue
        body = "\n\n".join(_memory_block(m, changed_id) for m in items)
        if category == ic.UNCHANGED:
            with st.expander(f"{titles[category]} ({len(items)})", icon=":material/history:"):
                st.markdown(body)
        else:
            st.markdown(f"**{titles[category]} ({len(items)})**\n\n{body}")


def outcome_banner() -> None:
    """The result of the last change attempt, as the backend reported it, in this workspace's store only."""
    result = st.session_state.get(OUTCOME_KEY)
    if not isinstance(result, _Result) or not result.claimed or result.store != _store():
        return
    if not result.finished.is_set():               # still saving after wait_for_save(): say so, never guess
        st.info("The change is still being saved. Reload the page in a moment to see the result.",
                title="Saving…", icon=":material/hourglass_top:")
        return
    if result.outcome is None:
        return
    _settle(result)
    summary, outcome = result.summary, result.outcome
    memory_id = summary["memory_id"]
    if outcome.ok and outcome.saved:
        start = (f"{outcome.valid_from} (an estimate: the day it was recorded)" if outcome.valid_from_approx
                 else f"{outcome.valid_from}")
        old_start = outcome.old_valid_from or "unknown (its estimated start was later than the change)"
        with st.container(border=True, key=PREFIX + "banner"):
            st.success(f"{_what(summary)}\n\n"
                       f"- **Recorded:** {ui.plain(outcome.decision)} on "
                       f"{ui.plain(str(outcome.changed_at).replace('T', ' '))}; the new value is M{outcome.new_memory_id}\n"
                       f"- **New value from:** {ui.plain(str(start))}\n"
                       f"- **Old value kept as history:** M{memory_id}, from {ui.plain(str(old_start))} to "
                       f"{ui.plain(str(outcome.old_valid_to))}\n"
                       f"- **Reported by:** {ui.plain(outcome.source)} ({TRUST_WORDS.get(outcome.trust, outcome.trust)})"
                       f"{' · a new source' if outcome.new_source else ''}\n"
                       "- **Dependent memories:** not rewritten; the ones below are flagged for revalidation",
                       title=f"Saved: M{memory_id} changed", icon=":material/published_with_changes:")
            if outcome.impacts is None:
                st.warning("The change is saved, but what it flags could not be worked out right after the save. "
                           "Reload the page: the cards below come from a fresh trace.", icon=":material/warning:")
            else:
                impacts_view(outcome.impacts, memory_id, ACTUAL)
                if outcome.forecast_matched is False:
                    st.warning("This differs from the forecast shown before saving (something else changed in "
                               "between). What is shown here is the actual result.", icon=":material/warning:")
    else:
        title = STATUS_TITLES.get(outcome.status, "Not recorded")
        if outcome.saved:          # never expected: the backend rolls back every unsuccessful save
            title = f"Not recorded ({ui.plain(outcome.status)})"
        st.error(f"{_what(summary)}\n\n{ui.plain(outcome.message)}", title=title, icon=":material/error:")
    st.button("Dismiss", key=PREFIX + "dismiss", icon=":material/close:", on_click=_dismiss)


def _source_note(conn, typed: str) -> None:
    if not typed.strip():
        return
    try:
        name, trust, new = ic.resolve_source(conn, typed)
    except ic.ItChangedRefused as exc:
        st.caption(f":orange[:material/block:] {ui.plain(exc.message)}")
        return
    if new:
        st.caption(f"*{ui.plain(name)}* is a new source. It will be recorded as **normal**: a named source, not "
                   "independently verified. A new source never becomes verified here.")
    else:
        st.caption(f"*{ui.plain(name)}* is a source MemoryMesh already knows, trusted as **{trust}**"
                   + (" (verified)." if trust == "verified" else ": a named source, not independently verified.")
                   + " That level is kept.")


def _form(conn, place: str, memory_id: int) -> None:
    row = conn.execute("SELECT m.id, m.attribute, m.value, m.scope, m.valid_from, m.valid_from_approx, m.status, "
                       "e.name FROM memories m JOIN entities e ON e.id = m.entity_id WHERE m.id = ?",
                       (memory_id,)).fetchone()
    held = st.session_state.get(HELD_KEY)
    if held and held[1:3] == (place, memory_id) and held[4].saving:
        with st.container(border=True, key=key(place, memory_id, "form")):
            st.caption("RECORD THAT IT CHANGED")
            st.markdown(":material/hourglass_top: This change is being saved. Its result appears at the top of "
                        "the page.")
        return
    held = (held if held and held[0] == _store() and held[1] == place and held[2] == memory_id
            and not held[4].claimed else None)
    locked = held is not None
    with st.container(border=True, key=key(place, memory_id, "form")):
        st.caption("RECORD THAT IT CHANGED")
        if row is not None:
            since = (f"since {row['valid_from']}{' (estimated)' if row['valid_from_approx'] else ''}"
                     if row["valid_from"] else "start unknown")
            st.markdown(f"**{ui.plain(row['name'])}** · {attribute_label(row['attribute'])}{_where(row['scope'])}: "
                        f"currently **{ui.plain(row['value'])}** · M{memory_id} · {since}")
        with st.container(horizontal=True, vertical_alignment="bottom"):
            st.text_input("New value", key=key(place, memory_id, "value"), disabled=locked, max_chars=ic.MAX_VALUE_CHARS,
                          placeholder="For example 3.12")
            st.date_input("When did it change? (optional)", value=None, key=key(place, memory_id, "date"),
                          disabled=locked, max_value=date.today(), format="YYYY-MM-DD",
                          help="Leave empty if you do not know: the day it is recorded is then used as an estimate.")
        source = st.text_input("Who reports the change?", key=key(place, memory_id, "source"), disabled=locked,
                               max_chars=ic.MAX_SOURCE_CHARS, placeholder="For example Config Scanner",
                               help="The person or system that saw the change. A new source is recorded as normal; "
                                    "an existing one keeps its trust; an unverified one cannot record a change.")
        _source_note(conn, source or "")
        st.text_area("How do you know it changed?", key=key(place, memory_id, "explanation"), disabled=locked,
                     height=80, max_chars=ic.MAX_EXPLANATION_CHARS,
                     placeholder="For example: The deployment pipeline log shows the upgrade on that day.",
                     help="Required. Say what you saw. Uncertain wording ('I think') is not accepted, and neither is "
                          "a correction (a value that was never right).")
        refusal = st.session_state.get(REFUSAL_KEY)
        if refusal and refusal[:2] == (place, memory_id):
            st.error(ui.plain(refusal[3]), title=STATUS_TITLES.get(refusal[2], "Not recorded"), icon=":material/error:")
        if not locked:
            with st.container(horizontal=True):
                st.button("Check", key=key(place, memory_id, "check"), type="primary", icon=":material/fact_check:",
                          on_click=_check, args=(place, memory_id),
                          help="Checks the change and shows what it would do. Nothing is saved yet.")
                st.button("Cancel", key=key(place, memory_id, "cancel"), on_click=_close, args=(place, memory_id))
            return
        p = held[3]
        when = (p.changed_on if p.changed_on
                else "not given: the day it is saved is used, marked as an estimate")
        st.info(f"{_what(held[4].summary)}\n\n"
                f"- **What will be recorded:** {ui.plain(p.decision)}: M{p.new_memory_id} becomes the current value; "
                f"M{p.memory_id} is kept as history, ending when the new value starts\n"
                f"- **Changed on:** {ui.plain(when)}\n"
                f"- **Reported by:** {ui.plain(p.source)} ({TRUST_WORDS.get(p.trust, p.trust)})"
                f"{' · a new source, recorded as normal' if p.new_source else ''}\n"
                f"- **Explanation:** *“{ui.plain(p.explanation)}”*\n"
                "- **Dependent memories:** not rewritten. Forecast of what the change flags:",
                title="Ready to record the change", icon=":material/fact_check:")
        impacts_view(p.forecast.impacts, p.memory_id, PREDICTED)
        with st.container(horizontal=True):
            st.button("Confirm change", key=key(place, memory_id, "confirm"), type="primary",
                      icon=":material/published_with_changes:", on_click=_confirm)
            st.button("Edit", key=key(place, memory_id, "edit"), icon=":material/edit:", on_click=_edit)
            st.button("Cancel", key=key(place, memory_id, "cancel"), on_click=_close, args=(place, memory_id))


def _notice(place: str, memory_id: int) -> None:
    notice = st.session_state.get(NOTICE_KEY)
    if notice and notice[:2] == (place, memory_id):
        st.caption(f":orange[:material/hourglass_top:] {ui.plain(notice[2])}")


def _form_if_open(conn, place: str, memory_id: int) -> bool:
    """Draw the form if it is open here. An It changed form whose memory has a Still True form open is closed
    (unless its change is being saved)."""
    if st.session_state.get(OPEN_KEY) != (place, memory_id):
        return False
    if _still_true_open(memory_id) and not _own_saving():
        _close(place, memory_id)
        return False
    _form(conn, place, memory_id)
    return True


def is_open(place: str, memory_id: int) -> bool:
    return st.session_state.get(OPEN_KEY) == (place, memory_id)


def action(conn, memory_id: int) -> None:
    """The 'It changed' control on one flagged memory's card. The page draws it only while Still True's form for
    this memory is closed."""
    if _form_if_open(conn, CARD, memory_id):
        return
    st.button("It changed…", key=key(CARD, memory_id, "open"), icon=":material/published_with_changes:",
              on_click=_open, args=(CARD, memory_id),
              help="Record the new value. You will see what it changes before anything is saved.")
    _notice(CARD, memory_id)


def _label(row) -> str:
    return (f"{row['entity_name']} · {attribute_label(row['attribute'])}"
            f"{'' if row['scope'] == 'general' else ' (' + row['scope'] + ')'}: {row['value']} · M{row['id']}")


def report_section(conn) -> None:
    """'Report a change': any current memory that can change, including upstream values that are never flagged."""
    ui.section("Report a change", "A value changed upstream or anywhere else? Record it here and see what it flags.")
    rows = ic.changeable(conn)
    if not rows:
        st.caption("No current value can be reported as changed here (links, one-off events and values of "
                   "attributes that hold several values are not changed this way).")
        return
    labels = {r["id"]: _label(r) for r in rows}
    open_now = st.session_state.get(OPEN_KEY)
    if open_now and open_now[0] == PICKER and open_now[1] in labels:
        if _form_if_open(conn, PICKER, open_now[1]):
            return
    picked = st.selectbox("Which value changed?", list(labels), index=None, key=PICK_KEY,
                          format_func=lambda i: labels.get(i, f"M{i}"), placeholder="Choose a current value")
    st.button("It changed…", key=PREFIX + "picker_open", icon=":material/published_with_changes:",
              disabled=picked is None, on_click=_open, args=(PICKER, picked),
              help="Opens the form for the chosen value. Nothing is saved until you confirm.")
    if picked is not None:
        _notice(PICKER, picked)
