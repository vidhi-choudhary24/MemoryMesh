"""'Review later' on the Impact & revalidation page (Stage 4D-4). Presentation only: eligibility, the
fingerprint, whether a deferral applies, and every write come from memorymesh.review_later.

On each flagged memory's card, beside "Still true…" and "It changed…":
  * "Review later…" opens a small form (optional reason, optional review-after date). "Defer review" saves one
    'deferred' record. The memory stays flagged and keeps counting as needing revalidation; nothing about it
    changes; "Still true" and "It changed" stay available on it.
  * While a deferral applies, the card shows it ("Review later · deferred on …") with "Review now", which only
    removes the mark (one 'reopened' record). It never confirms anything. "Review later…" is not offered again
    until the deferral is reopened or no longer applies.
  * A deferral that no longer applies (the flags changed, the flag was cleared, the memory changed) is shown
    as such, with why.
On a database without the review_deferrals table (schema version 0) nothing is offered; the page says why.

One form per memory: the page draws only the open form of a card. Opening Review later closes Still True's or
It changed's form for that memory unless it is being saved (then Review later waits); a Review later form whose
memory gets another form is closed (sync()). Still True's and It changed's state are read and closed through
their own keys and _close(); ui/still_true.py and ui/it_changed.py are not changed.

Rapid clicks: the Stage 4D-2 / 4D-2A / 4D-3 pattern. The held deferral (the fingerprint shown on screen and its
_Result) is kept up to date by each render of the form; "Defer review" reads session state, claims the _Result
under its own lock and, from the claim to the end of the save, does not touch session state; the outcome is a
plain assignment and `finished` is set on every path. "Review now" holds one _Result per deferral, made when its
button is drawn. The page calls wait_for_save() before it traces.

All session state used here starts with state.ACTION_STATE_PREFIX, so a workspace switch clears it; a held
action also carries its store and is saved only if that is still the Dependency workspace being shown.
"""
import functools
import threading
from datetime import date
from typing import Optional

import streamlit as st

from memorymesh import review_later as rl

from . import components as ui
from . import it_changed
from . import state
from . import still_true

PREFIX = state.ACTION_STATE_PREFIX + "review_later:"
OPEN_KEY = PREFIX + "open"              # the memory whose form is open
HELD_KEY = PREFIX + "held"              # (store, memory id, fingerprint shown, _Result) for the open form
OUTCOME_KEY = PREFIX + "outcome"        # _Result of the last claimed deferral or reopening
REFUSAL_KEY = PREFIX + "refusal"        # (memory id, status, message) of the last refused deferral
NOTICE_KEY = PREFIX + "notice"          # (memory id, message): why the form could not open
REOPEN_PREFIX = PREFIX + "reopen:"      # + deferral id -> (store, memory id, deferral id, _Result)

SAVE_WAIT_SECONDS = 30
UNKNOWN = "unknown"                     # UI only: the save raised, so whether it was saved is not known
DEFER, REOPEN = "defer", "reopen"

STATUS_TITLES = {
    rl.UNAVAILABLE: "Review later is not available here: nothing was saved",
    rl.NOT_ELIGIBLE: "Nothing to review later: nothing was saved",
    rl.ALREADY_DEFERRED: "Already marked 'review later': nothing was saved",
    rl.NOT_DEFERRED: "Not marked 'review later' any more: nothing was saved",
    rl.INVALID_REASON: "Reason not accepted: nothing was saved",
    rl.INVALID_DATE: "Date not accepted: nothing was saved",
    rl.STALE: "The flags changed since they were shown: nothing was saved",
    rl.FAILED: "Database error: nothing was saved",
    UNKNOWN: "The save stopped unexpectedly",
}


def key(memory_id: int, name: str) -> str:
    return f"{PREFIX}card:{memory_id}:{name}"


def _store() -> str:
    return state.current_store()


def _clear_form(memory_id: int) -> None:
    for name in ("reason", "after"):
        st.session_state.pop(key(memory_id, name), None)


class _Result:
    """One deferral's or reopening's attempt to save. Only plain attributes and its own lock are used while
    saving: no session state."""

    def __init__(self, store: str, memory_id: int, kind: str):
        self.store, self.memory_id, self.kind = store, memory_id, kind
        self._claim = threading.Lock()
        self.claimed = False
        self.outcome: Optional[rl.ReviewLaterOutcome] = None
        self.finished = threading.Event()
        self.settled = False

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
    """What follows from a finished deferral: success closes the form, a refusal is noted on it. Safe to repeat."""
    if result.settled or result.outcome is None:
        return
    if result.kind == DEFER:
        held = st.session_state.get(HELD_KEY)
        if held is not None and held[3] is result:
            st.session_state.pop(HELD_KEY, None)
        if result.outcome.ok:
            if st.session_state.get(OPEN_KEY) == result.memory_id:
                st.session_state.pop(OPEN_KEY, None)
            _clear_form(result.memory_id)
            st.session_state.pop(REFUSAL_KEY, None)
        else:
            st.session_state[REFUSAL_KEY] = (result.memory_id, result.outcome.status, result.outcome.message)
    result.settled = True


def wait_for_save(timeout: Optional[float] = None) -> None:
    """Called by the page before it traces: if a deferral or reopening is being saved (in a run a further click
    stopped), wait for it (at most SAVE_WAIT_SECONDS)."""
    result = st.session_state.get(OUTCOME_KEY)
    if isinstance(result, _Result) and result.claimed:
        result.finished.wait(SAVE_WAIT_SECONDS if timeout is None else timeout)


def _save(result: "_Result", memory_id: int, same_store: bool, call) -> None:
    """Everything between the claim and the end of the save. Touches no session state; always sets finished."""
    try:
        if not same_store:
            outcome = rl.ReviewLaterOutcome(rl.STALE, "This was shown for another database. Nothing was saved; "
                                                      "look at it again.", memory_id=memory_id)
        else:
            try:
                outcome = call(functools.partial(state.write_connection, result.store))
            except state.WorkspaceConfigError as exc:
                outcome = rl.ReviewLaterOutcome(rl.FAILED, f"Nothing was saved: {exc}", memory_id=memory_id)
        result.outcome = outcome                   # plain assignment: cannot be interrupted
    except BaseException as exc:
        result.outcome = rl.ReviewLaterOutcome(
            UNKNOWN, f"The save stopped with an unexpected error ({type(exc).__name__}). Whether anything was "
                     "saved is not known: reload the page before trying again.", memory_id=memory_id)
        raise
    finally:
        result.finished.set()


# ---------------- the other two forms (read and closed through their own keys) ----------------

def _still_true_saving(memory_id: int) -> bool:
    held = st.session_state.get(still_true.HELD_KEY)
    return bool(held and held[1] == memory_id and held[3].claimed and not held[3].finished.is_set())


def _it_changed_saving(memory_id: int) -> bool:
    held = st.session_state.get(it_changed.HELD_KEY)
    return bool(held and held[2] == memory_id and held[4].saving)


def _other_form_open(memory_id: int) -> bool:
    return (st.session_state.get(still_true.OPEN_KEY) == memory_id
            or it_changed.is_open(it_changed.CARD, memory_id) or it_changed.is_open(it_changed.PICKER, memory_id))


def _own_saving() -> bool:
    held = st.session_state.get(HELD_KEY)
    return bool(held and held[3].saving)


def _reopen_saving(memory_id: int) -> bool:
    return any(isinstance(v, tuple) and v[1] == memory_id and v[3].saving
               for k, v in st.session_state.items() if str(k).startswith(REOPEN_PREFIX))


# ---------------- callbacks ----------------

def _open(memory_id) -> None:
    st.session_state.pop(NOTICE_KEY, None)
    if not isinstance(memory_id, int):
        return
    if _own_saving():
        st.session_state[NOTICE_KEY] = (memory_id, "A deferral is still being saved. Wait for its result.")
        return
    if _still_true_saving(memory_id) or _it_changed_saving(memory_id):
        st.session_state[NOTICE_KEY] = (memory_id, f"A confirmation or change of M{memory_id} is being saved. "
                                                   "Wait for its result first.")
        return
    if st.session_state.get(still_true.OPEN_KEY) == memory_id:           # one form per memory
        still_true._close(memory_id)
    for place in (it_changed.CARD, it_changed.PICKER):
        if it_changed.is_open(place, memory_id):
            it_changed._close(place, memory_id)
    previous = st.session_state.get(OPEN_KEY)
    for k in (HELD_KEY, REFUSAL_KEY):
        st.session_state.pop(k, None)
    if previous is not None:
        _clear_form(previous)
    st.session_state[OPEN_KEY] = memory_id


def _close(memory_id: int) -> None:
    if _own_saving():                              # a deferral is being saved: keep it to show its result
        return
    for k in (OPEN_KEY, HELD_KEY, REFUSAL_KEY, NOTICE_KEY):
        st.session_state.pop(k, None)
    _clear_form(memory_id)


def _confirm() -> None:
    """Save the held deferral, once. Session state is read first; then the attempt is claimed and saved with no
    session-state access until the save is over."""
    held = st.session_state.get(HELD_KEY)
    if held is None:
        return
    store, memory_id, fingerprint, result = held
    same_store = store == _store() and store == state.DEPENDENCY_WORKSPACE
    reason = st.session_state.get(key(memory_id, "reason"))
    after = st.session_state.get(key(memory_id, "after"))
    if st.session_state.get(OUTCOME_KEY) is not result:
        st.session_state[OUTCOME_KEY] = result
    if not result.claim():                         # the last step before the save; a further click stops here
        return
    _save(result, memory_id, same_store,
          lambda writer: rl.defer_review(writer, memory_id, fingerprint, reason, after))
    _settle(result)


def _reopen(memory_id: int, deferral_id: int) -> None:
    held = st.session_state.get(REOPEN_PREFIX + str(deferral_id))
    if held is None or held[1] != memory_id or held[2] != deferral_id:
        return
    store, _, _, result = held
    same_store = store == _store() and store == state.DEPENDENCY_WORKSPACE
    if st.session_state.get(OUTCOME_KEY) is not result:
        st.session_state[OUTCOME_KEY] = result
    if not result.claim():
        return
    _save(result, memory_id, same_store, lambda writer: rl.reopen_review(writer, memory_id, deferral_id))
    _settle(result)


def _dismiss() -> None:
    result = st.session_state.get(OUTCOME_KEY)
    if isinstance(result, _Result) and result.saving:
        return
    st.session_state.pop(OUTCOME_KEY, None)


# ---------------- what is drawn ----------------

def _when(stamp) -> str:
    return ui.plain(str(stamp).replace("T", " ")) if stamp else "unknown"


def outcome_banner() -> None:
    """The result of the last deferral or reopening, as the backend reported it, in this workspace's store only."""
    result = st.session_state.get(OUTCOME_KEY)
    if not isinstance(result, _Result) or not result.claimed or result.store != _store():
        return
    if not result.finished.is_set():
        st.info("This is still being saved. Reload the page in a moment to see the result.", title="Saving…",
                icon=":material/hourglass_top:")
        return
    if result.outcome is None:
        return
    _settle(result)
    outcome, memory_id = result.outcome, result.memory_id
    if outcome.ok and outcome.saved:
        lines = [ui.plain(outcome.message)]
        if outcome.status == rl.DEFERRED:
            if outcome.reason:
                lines.append(f"**Reason:** *“{ui.plain(outcome.reason)}”*")
            if outcome.review_after:
                lines.append(f"**Review after:** {ui.plain(outcome.review_after)}")
            title = f"Review later: M{memory_id}"
        else:
            title = f"Review reopened: M{memory_id}"
        st.success("\n\n".join(lines), title=title, icon=":material/schedule:")
    else:
        title = STATUS_TITLES.get(outcome.status, "Not saved")
        if outcome.saved:          # never expected: every unsuccessful write is rolled back
            title = f"Not saved ({ui.plain(outcome.status)})"
        st.error(ui.plain(outcome.message), title=title, icon=":material/error:")
    st.button("Dismiss", key=PREFIX + "dismiss", icon=":material/close:", on_click=_dismiss)


def unavailable_notice(conn) -> None:
    st.caption(f":material/schedule: {ui.plain(rl.unavailable_message(conn))}")


def status_line(memory_id: int, status: rl.DeferralStatus) -> None:
    """The card's deferral line: an active deferral with "Review now", or why an earlier one no longer applies."""
    if status.state == rl.ACTIVE:
        today = date.today().isoformat()
        parts = [f"deferred on {_when(status.created_at)}"]
        if status.review_after:
            parts.append(f"review after {ui.plain(status.review_after)}" + (" (due)" if status.due(today) else ""))
        with st.container(border=True, key=key(memory_id, "deferred")):
            st.markdown(f":material/schedule: **Review later** · {' · '.join(parts)}")
            if status.reason:
                st.caption(f"*“{ui.plain(status.reason)}”*")
            st.caption("It still needs revalidation; nothing about it was changed.")
            entry_key = REOPEN_PREFIX + str(status.deferral_id)
            entry = st.session_state.get(entry_key)
            if entry is not None and entry[3].saving:
                st.caption(":material/hourglass_top: Reopening…")
                return
            if (entry is None or entry[0] != _store() or entry[1] != memory_id
                    or (entry[3].claimed and entry[3].finished.is_set())):
                st.session_state[entry_key] = (_store(), memory_id, status.deferral_id,
                                               _Result(_store(), memory_id, REOPEN))
            st.button("Review now", key=key(memory_id, "reopen"), icon=":material/replay:", on_click=_reopen,
                      args=(memory_id, status.deferral_id),
                      help="Removes the 'review later' mark. It does not confirm anything: then use Still true "
                           "or It changed.")
    elif status.state == rl.INACTIVE:
        st.caption(f":material/history: An earlier 'review later' (deferred on {_when(status.created_at)}) no "
                   f"longer applies: {ui.plain('; '.join(status.why))}.")


def sync(memory_id: int) -> None:
    """Close this memory's Review later form if Still True's or It changed's form is open for it (unless the
    deferral is being saved). The page calls it before drawing the card."""
    if st.session_state.get(OPEN_KEY) == memory_id and _other_form_open(memory_id) and not _own_saving():
        _close(memory_id)


def is_open(memory_id: int) -> bool:
    return st.session_state.get(OPEN_KEY) == memory_id


def _form(memory_id: int, flags: rl.FlagState) -> None:
    held = st.session_state.get(HELD_KEY)
    if held and held[1] == memory_id and held[3].saving:
        with st.container(border=True, key=key(memory_id, "form")):
            st.caption("REVIEW LATER")
            st.markdown(":material/hourglass_top: This deferral is being saved. Its result appears at the top of "
                        "the page.")
        return
    store = _store()
    if not (held and held[0] == store and held[1] == memory_id and held[2] == flags.fingerprint
            and not held[3].claimed):
        # What the person sees now is what a click on "Defer review" refers to
        st.session_state[HELD_KEY] = (store, memory_id, flags.fingerprint, _Result(store, memory_id, DEFER))
    with st.container(border=True, key=key(memory_id, "form")):
        st.caption("REVIEW LATER")
        st.markdown("Mark it to come back to. It stays flagged and keeps counting as needing revalidation; "
                    "nothing about it is changed, and **Still true** and **It changed** stay available.")
        st.text_area("Reason (optional)", key=key(memory_id, "reason"), height=68, max_chars=rl.MAX_REASON_CHARS,
                     placeholder="For example: waiting for the platform team's upgrade report.")
        st.date_input("Review after (optional)", value=None, key=key(memory_id, "after"), min_value=date.today(),
                      format="YYYY-MM-DD", help="Only a reminder shown on the card. Nothing happens automatically.")
        refusal = st.session_state.get(REFUSAL_KEY)
        if refusal and refusal[0] == memory_id:
            st.error(ui.plain(refusal[2]), title=STATUS_TITLES.get(refusal[1], "Not saved"), icon=":material/error:")
        with st.container(horizontal=True):
            st.button("Defer review", key=key(memory_id, "confirm"), type="primary", icon=":material/schedule:",
                      on_click=_confirm, help="Saves the 'review later' mark. Nothing else is changed.")
            st.button("Cancel", key=key(memory_id, "cancel"), on_click=_close, args=(memory_id,))


def action(memory_id: int, flags: Optional[rl.FlagState], status: rl.DeferralStatus) -> None:
    """The 'Review later' control on one flagged memory's card: the form if it is open here, else the button
    (not while a deferral of this memory applies, or while its reopening is being saved)."""
    if flags is None:
        return
    if is_open(memory_id):
        _form(memory_id, flags)
        return
    if status.active or _reopen_saving(memory_id):
        return
    st.button("Review later…", key=key(memory_id, "open"), icon=":material/schedule:", on_click=_open,
              args=(memory_id,), help="Come back to it later. It stays flagged; nothing is confirmed or changed.")
    notice = st.session_state.get(NOTICE_KEY)
    if notice and notice[0] == memory_id:
        st.caption(f":orange[:material/hourglass_top:] {ui.plain(notice[1])}")
