"""'Manage dependencies' (Stage 4E): the list of dependency links with their state, and the Edit and Remove forms.
Presentation only: what a link is, its problems, the checks, the forecast and every write come from
memorymesh.dependency_manage.

Each link is a card (what it is, how it is followed, its problems, details). "Edit…" and "Remove…" open a form on
the card; one form at a time on the page. A form works in two steps, as "It changed" does:
  1. "Check" reads only: dependency_manage.prepare_edit / prepare_removal validate and forecast (on a disposable
     copy) what the change does to every flag. A refusal is shown on the form; nothing is saved.
  2. The checked change is held and the inputs are locked: the preview shows the link before and after, the
     notes, and every memory whose revalidation state changes. "Confirm" saves exactly what was checked
     (dependency_manage.commit_change: write lock, one transaction, stale checks); "Change inputs" unlocks the
     form; "Cancel" closes it.

Rapid clicks: the Stage 4D-2 / 4D-3 / 4D-4 pattern. "Confirm" reads session state, claims the held _Result under
its own lock and, from the claim to the end of the save, does not touch session state; the outcome is a plain
assignment and `finished` is set on every path. The page calls wait_for_save() before it reads the links.

All session state used here starts with state.ACTION_STATE_PREFIX, so a workspace switch clears it; a held change
also carries its store and is saved only if that is still the Dependency workspace being shown.
"""
import functools
import threading
from typing import Optional

import streamlit as st

from memorymesh import dependency_manage as dm
from memorymesh.dependency_form import SCOPES
from memorymesh.normalize import DEPENDENCY_ATTRIBUTES, attribute_label

from . import components as ui
from . import it_changed
from . import state

PREFIX = state.ACTION_STATE_PREFIX + "links:"
OPEN_KEY = PREFIX + "open"              # (kind, link id) of the open form
HELD_KEY = PREFIX + "held"              # (store, kind, link id, ChangePlan, _Result) after a successful check
OUTCOME_KEY = PREFIX + "outcome"        # _Result of the last checked change (shown once it has been saved)
REFUSAL_KEY = PREFIX + "refusal"        # (kind, link id, status, message) of the last refused check
NOTICE_KEY = PREFIX + "notice"          # message: why a form could not open
FILTER_KEY = PREFIX + "filter"

SAVE_WAIT_SECONDS = 30
UNKNOWN = "unknown"                     # UI only: the save raised, so whether it was saved is not known
EDIT, REMOVE = dm.EDIT, dm.REMOVE

SHOW_ALL, SHOW_ATTENTION, SHOW_CARRYING = "All links", "Need attention", "Carry a change now"
FILTERS = (SHOW_ALL, SHOW_ATTENTION, SHOW_CARRYING)

STATUS_TITLES = {
    dm.NOT_ELIGIBLE: "This link cannot be changed: nothing was saved",
    dm.INVALID: "The edited link is not valid: nothing was saved",
    dm.NO_CHANGE: "Nothing to change: nothing was saved",
    dm.DUPLICATE: "That link is already recorded: nothing was saved",
    dm.UNTRUSTED_SOURCE: "Source not accepted: nothing was saved",
    dm.INVALID_EXPLANATION: "Reason not accepted: nothing was saved",
    dm.STALE: "Memory changed since this was checked: nothing was saved",
    dm.UNEXPECTED_DECISION: "MemoryMesh would not record this link: nothing was saved",
    dm.FAILED: "Database error: nothing was saved",
    UNKNOWN: "The save stopped unexpectedly",
}
PREDICTED = {
    it_changed.ic.NEW: "Would newly need revalidation",
    it_changed.ic.ANOTHER_REASON: "Would gain another reason",
    it_changed.ic.REASON_CHANGED: "Reasons would change",
    it_changed.ic.CLEARED: "Would no longer be flagged",
    it_changed.ic.UNCHANGED: "Flagged before and after, for the same reasons",
}
ACTUAL = {
    it_changed.ic.NEW: "Now need revalidation",
    it_changed.ic.ANOTHER_REASON: "Gained another reason",
    it_changed.ic.REASON_CHANGED: "Reasons changed",
    it_changed.ic.CLEARED: "No longer flagged",
    it_changed.ic.UNCHANGED: "Flagged before and after, for the same reasons",
}
SEVERITY = {dm.BROKEN: (st.error, ":material/link_off:"), dm.WARNING: (st.warning, ":material/warning:"),
            dm.INFO: (st.info, ":material/published_with_changes:")}


def key(kind: str, link_id: int, name: str) -> str:
    return f"{PREFIX}{kind}:{link_id}:{name}"


def card_key(link_id: int, name: str) -> str:
    return f"{PREFIX}card:{link_id}:{name}"


def _store() -> str:
    return state.current_store()


def _clear_form(kind: str, link_id: int) -> None:
    for name in ("upstream", "type", "scope", "source", "reason"):
        st.session_state.pop(key(kind, link_id, name), None)


class _Result:
    """One checked change's attempt to save. Only plain attributes and its own lock are used while saving."""

    def __init__(self, store: str, kind: str, link_id: int):
        self.store, self.kind, self.link_id = store, kind, link_id
        self._claim = threading.Lock()
        self.claimed = False
        self.outcome: Optional[dm.ChangeOutcome] = None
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


def _own_saving() -> bool:
    held = st.session_state.get(HELD_KEY)
    if held and held[4].saving:
        return True
    result = st.session_state.get(OUTCOME_KEY)
    return isinstance(result, _Result) and result.saving


def _settle(result: "_Result") -> None:
    """What follows a finished save: success closes the form, a refusal is noted on it. Safe to repeat."""
    if result.settled or result.outcome is None:
        return
    held = st.session_state.get(HELD_KEY)
    if held is not None and held[4] is result:
        st.session_state.pop(HELD_KEY, None)
    if result.outcome.ok:
        if st.session_state.get(OPEN_KEY) == (result.kind, result.link_id):
            st.session_state.pop(OPEN_KEY, None)
        _clear_form(result.kind, result.link_id)
        st.session_state.pop(REFUSAL_KEY, None)
    else:
        st.session_state[REFUSAL_KEY] = (result.kind, result.link_id, result.outcome.status, result.outcome.message)
    result.settled = True


def wait_for_save(timeout: Optional[float] = None) -> None:
    """Called by the page before it reads the links: if a change is being saved (in a run a further click
    stopped), wait for it (at most SAVE_WAIT_SECONDS)."""
    result = st.session_state.get(OUTCOME_KEY)
    if isinstance(result, _Result) and result.claimed:
        result.finished.wait(SAVE_WAIT_SECONDS if timeout is None else timeout)


def _save(result: "_Result", plan, same_store: bool) -> None:
    """Everything between the claim and the end of the save. Touches no session state; always sets finished."""
    try:
        if not same_store:
            outcome = dm.ChangeOutcome(dm.STALE, "This change was checked on another database. Nothing was saved; "
                                                 "check it again.", result.kind, result.link_id)
        else:
            try:
                outcome = dm.commit_change(functools.partial(state.write_connection, result.store), plan)
            except state.WorkspaceConfigError as exc:
                outcome = dm.ChangeOutcome(dm.FAILED, f"Nothing was saved: {exc}", result.kind, result.link_id)
        result.outcome = outcome                   # plain assignment: cannot be interrupted
    except BaseException as exc:
        result.outcome = dm.ChangeOutcome(
            UNKNOWN, f"The save stopped with an unexpected error ({type(exc).__name__}). Whether anything was saved "
                     "is not known: reload the page before trying again.", result.kind, result.link_id)
        raise
    finally:
        result.finished.set()


# ---------------- callbacks ----------------

def _open(kind: str, link_id) -> None:
    st.session_state.pop(NOTICE_KEY, None)
    if kind not in (EDIT, REMOVE) or not isinstance(link_id, int):
        return
    if _own_saving():
        st.session_state[NOTICE_KEY] = "A change is still being saved. Wait for its result."
        return
    previous = st.session_state.get(OPEN_KEY)
    for k in (HELD_KEY, REFUSAL_KEY):
        st.session_state.pop(k, None)
    if previous is not None:
        _clear_form(*previous)
    st.session_state[OPEN_KEY] = (kind, link_id)


def _close(kind: str, link_id: int) -> None:
    if _own_saving():                              # a confirmed change is being saved: keep it to show its result
        return
    for k in (OPEN_KEY, HELD_KEY, REFUSAL_KEY, NOTICE_KEY):
        st.session_state.pop(k, None)
    _clear_form(kind, link_id)


def _unlock() -> None:
    held = st.session_state.get(HELD_KEY)
    if held is not None and not held[4].claimed:
        st.session_state.pop(HELD_KEY, None)


def _check(kind: str, link_id: int) -> None:
    """Check and forecast the change (reads only). The inputs are passed to the backend unchanged."""
    if _own_saving():                              # never drop a change that is being saved, or its result
        return
    for k in (HELD_KEY, REFUSAL_KEY, OUTCOME_KEY):
        st.session_state.pop(k, None)
    source = st.session_state.get(key(kind, link_id, "source"), "")
    reason = st.session_state.get(key(kind, link_id, "reason"), "")
    try:
        if kind == EDIT:
            plan = dm.prepare_edit(state.conn(), link_id, st.session_state.get(key(kind, link_id, "upstream")),
                                   st.session_state.get(key(kind, link_id, "type")),
                                   st.session_state.get(key(kind, link_id, "scope")), source, reason)
        else:
            plan = dm.prepare_removal(state.conn(), link_id, source, reason)
    except dm.DependencyChangeRefused as exc:
        st.session_state[REFUSAL_KEY] = (kind, link_id, exc.status, exc.message)
        return
    except state.WorkspaceConfigError as exc:
        st.session_state[REFUSAL_KEY] = (kind, link_id, dm.FAILED, f"Nothing was checked: {exc}")
        return
    store = _store()
    result = _Result(store, kind, link_id)
    st.session_state[OUTCOME_KEY] = result          # registered first: never a held change without it
    st.session_state[HELD_KEY] = (store, kind, link_id, plan, result)


def _confirm() -> None:
    """Save the held change, once. Session state is read first; the change is then claimed and, with no
    session-state access until the save is over, saved and its outcome put on its _Result."""
    held = st.session_state.get(HELD_KEY)
    if held is None:
        return
    store, kind, link_id, plan, result = held
    same_store = store == _store() and store == state.DEPENDENCY_WORKSPACE
    if st.session_state.get(OUTCOME_KEY) is not result:
        st.session_state[OUTCOME_KEY] = result
    if not result.claim():                         # the last step before the save; a further click stops here
        return
    _save(result, plan, same_store)
    _settle(result)


def _dismiss() -> None:
    result = st.session_state.get(OUTCOME_KEY)
    if isinstance(result, _Result) and result.saving:
        return
    st.session_state.pop(OUTCOME_KEY, None)


# ---------------- what is drawn ----------------

def _where(scope: str) -> str:
    return "every environment" if scope == "general" else ui.plain(scope)


def outcome_banner() -> None:
    """The result of the last confirmed change, as the backend reported it, in this workspace's store only."""
    result = st.session_state.get(OUTCOME_KEY)
    if not isinstance(result, _Result) or not result.claimed or result.store != _store():
        return
    if not result.finished.is_set():
        st.info("This change is still being saved. Reload the page in a moment to see the result.", title="Saving…",
                icon=":material/hourglass_top:")
        return
    if result.outcome is None:
        return
    _settle(result)
    outcome = result.outcome
    if outcome.ok and outcome.saved:
        title = (f"Link removed: M{outcome.link_id}" if outcome.status == dm.REMOVED
                 else f"Link edited: M{outcome.link_id} → M{outcome.new_link_id}")
        with st.container(border=True, key=PREFIX + "banner"):
            st.success(ui.plain(outcome.message), title=title, icon=":material/check_circle:")
            st.caption("Dependent memories were not rewritten. What the change did to every flag, measured inside the "
                       "save" + ("" if outcome.forecast_matched else " (it differs from the forecast)") + ":")
            it_changed.impacts_view(outcome.impacts, -1, ACTUAL)
    else:
        title = STATUS_TITLES.get(outcome.status, "Not saved")
        if outcome.saved:          # never expected: every unsuccessful write is rolled back
            title = f"Not saved ({ui.plain(outcome.status)})"
        st.error(ui.plain(outcome.message), title=title, icon=":material/error:")
    st.button("Dismiss", key=PREFIX + "dismiss", icon=":material/close:", on_click=_dismiss)


def _facts(items, empty: str) -> str:
    if not items:
        return empty
    return "\n".join(f"- {attribute_label(f.attribute)} ({_where(f.scope)}): **{ui.plain(f.value)}** · M{f.memory_id}"
                     + (" · :orange[needs revalidation]" if f.flagged else "") for f in items)


def _details(link: dm.LinkView) -> None:
    with st.expander("Details", icon=":material/info:"):
        upstream = ui.plain(link.upstream or link.upstream_value)
        st.markdown(f"**Watches** {upstream}'s {link.type} ({_where(link.scope)}):\n\n"
                    + _facts(link.upstream_values, "- nothing yet"))
        st.markdown(f"**Can mark** {ui.plain(link.dependent)}'s current facts ({_where(link.scope)}):\n\n"
                    + _facts(link.covers, "- none"))
        if link.relied_on_by:
            st.markdown("**Continues to:** " + ", ".join(f"{ui.plain(name)} [M{i}]" for i, name in link.relied_on_by)
                        + " (a change reaching " + ui.plain(link.dependent) + " goes on to them)")
        st.caption(f"Recorded {ui.plain(str(link.recorded_at).replace('T', ' '))} from {ui.plain(link.source)}. "
                   "The link itself is never marked for revalidation.")


def _preview(plan: dm.ChangePlan) -> None:
    lines = [f"- **Now:** {ui.plain(plan.before.rstrip('.'))} · M{plan.link_id}"]
    if plan.kind == EDIT:
        lines.append(f"- **After:** {ui.plain(plan.after.rstrip('.'))} · a new link; M{plan.link_id} is kept as "
                     "history")
    else:
        lines.append(f"- **After:** no link; M{plan.link_id} is kept as history (nothing is deleted)")
    lines.append(f"- **By:** {ui.plain(plan.source)} ({ui.plain(plan.trust)})"
                 + (" · a new source, recorded as normal" if plan.new_source else ""))
    lines.append(f"- **Reason:** *“{ui.plain(plan.explanation)}”*")
    lines += [f"- {ui.plain(n)}" for n in plan.notes]
    lines.append("- **Dependent memories:** not rewritten. Forecast of their revalidation state:")
    st.info("\n".join(lines), title="Ready to " + ("save the edited link" if plan.kind == EDIT else "remove the link"),
            icon=":material/fact_check:")
    if plan.forecast.changes_flags:
        it_changed.impacts_view(plan.forecast.impacts, -1, PREDICTED)
    else:
        st.markdown("No memory's revalidation state changes."
                    + (" These stay flagged as they are:" if plan.forecast.impacts else ""))
        if plan.forecast.impacts:
            it_changed.impacts_view(plan.forecast.impacts, -1, PREDICTED)


def _upstream_choices(conn, link: dm.LinkView) -> list:
    names = [r["name"] for r in conn.execute("SELECT name FROM entities ORDER BY name COLLATE NOCASE")]
    current = link.upstream or link.upstream_value
    return ([current] if current not in names else []) + names


def _form(conn, kind: str, link: dm.LinkView) -> None:
    link_id = link.memory_id
    held = st.session_state.get(HELD_KEY)
    if held and held[1:3] == (kind, link_id) and held[4].saving:
        with st.container(border=True, key=key(kind, link_id, "form")):
            st.markdown(":material/hourglass_top: This change is being saved. Its result appears at the top of the "
                        "page.")
        return
    held = (held if held and held[0] == _store() and held[1:3] == (kind, link_id) and not held[4].claimed else None)
    locked = held is not None
    with st.container(border=True, key=key(kind, link_id, "form")):
        if kind == EDIT:
            st.caption("EDIT THIS LINK")
            st.markdown("Change what it points to, its type or its environment. The dependent subject stays "
                        f"**{ui.plain(link.dependent)}** (to link another subject, remove this one and add a new link).")
            choices = _upstream_choices(conn, link)
            k = key(kind, link_id, "upstream")
            if st.session_state.get(k) not in choices:
                st.session_state[k] = link.upstream or link.upstream_value
            types = list(DEPENDENCY_ATTRIBUTES)
            if st.session_state.get(key(kind, link_id, "type")) not in types:
                st.session_state[key(kind, link_id, "type")] = link.attribute
            if st.session_state.get(key(kind, link_id, "scope")) not in SCOPES:
                st.session_state[key(kind, link_id, "scope")] = link.scope if link.scope in SCOPES else "general"
            with st.container(horizontal=True):
                st.selectbox("Depends on", choices, key=k, disabled=locked,
                             help="Only subjects this workspace knows can be named.")
                st.selectbox("For its", types, key=key(kind, link_id, "type"), disabled=locked,
                             format_func=dm.type_label)
                st.selectbox("Environment", list(SCOPES), key=key(kind, link_id, "scope"), disabled=locked,
                             format_func=lambda s: "every environment" if s == "general" else s)
        else:
            st.caption("REMOVE THIS LINK")
            st.markdown(f"**{ui.plain(link.sentence())}** stops being a current link. It is kept as history with your "
                        "reason; nothing is deleted, and no fact of either subject is changed.")
        st.text_input("Who is making this change?", key=key(kind, link_id, "source"), disabled=locked,
                      max_chars=120, placeholder="For example Platform Team",
                      help="A new source is recorded as normal; an existing one keeps its trust; an unverified one "
                           "cannot change links.")
        st.text_area("Why?", key=key(kind, link_id, "reason"), disabled=locked, height=70,
                     max_chars=dm.MAX_EXPLANATION_CHARS,
                     placeholder="For example: The deployment manifest no longer lists this runtime.",
                     help="Required: what you checked. Uncertain wording ('I think') is not accepted.")
        refusal = st.session_state.get(REFUSAL_KEY)
        if refusal and refusal[:2] == (kind, link_id):
            st.error(ui.plain(refusal[3]), title=STATUS_TITLES.get(refusal[2], "Not saved"), icon=":material/error:")
        if not locked:
            with st.container(horizontal=True):
                st.button("Check", key=key(kind, link_id, "check"), type="primary", icon=":material/fact_check:",
                          on_click=_check, args=(kind, link_id),
                          help="Checks the change and shows what it would do. Nothing is saved yet.")
                st.button("Cancel", key=key(kind, link_id, "cancel"), on_click=_close, args=(kind, link_id))
            return
        _preview(held[3])
        with st.container(horizontal=True):
            st.button("Confirm edit" if kind == EDIT else "Confirm removal", key=key(kind, link_id, "confirm"),
                      type="primary", icon=":material/save:" if kind == EDIT else ":material/link_off:",
                      on_click=_confirm)
            st.button("Change inputs", key=key(kind, link_id, "unlock"), icon=":material/edit:", on_click=_unlock)
            st.button("Cancel", key=key(kind, link_id, "cancel"), on_click=_close, args=(kind, link_id))


def card(conn, link: dm.LinkView) -> None:
    """One link: what it is, its state, its problems, and its Edit / Remove controls."""
    with st.container(border=True, key=card_key(link.memory_id, "card")):
        badges = [f":blue-badge[{ui.plain(link.type)}]", f":gray-badge[{_where(link.scope)}]"]
        if link.broken:
            badges.append(":red-badge[:material/link_off: not followed]")
        elif link.flags:
            badges.append(":orange-badge[:material/published_with_changes: carries a change]")
        else:
            badges.append(":green-badge[:material/link: followed]")
        st.markdown(f"**{ui.plain(link.dependent)}** depends on **{ui.plain(link.upstream or link.upstream_value)}** "
                    f"· M{link.memory_id}")
        st.markdown(" ".join(badges))
        for issue in link.issues:
            show, icon = SEVERITY[issue.severity]
            show(ui.plain(issue.message), title=issue.title, icon=icon)
        _details(link)
        opened = st.session_state.get(OPEN_KEY)
        if opened and opened[1] == link.memory_id:
            _form(conn, opened[0], link)
            return
        with st.container(horizontal=True):
            st.button("Edit…", key=card_key(link.memory_id, "edit"), icon=":material/edit:", on_click=_open,
                      args=(EDIT, link.memory_id), help="Point it at another subject, or change its type or "
                                                        "environment. Previewed before anything is saved.")
            st.button("Remove…", key=card_key(link.memory_id, "remove"), icon=":material/link_off:", on_click=_open,
                      args=(REMOVE, link.memory_id), help="End this link. It is kept as history; no memory is "
                                                          "deleted. Previewed before anything is saved.")


def notice() -> None:
    message = st.session_state.get(NOTICE_KEY)
    if message:
        st.caption(f":orange[:material/hourglass_top:] {ui.plain(message)}")


def selected(links: list, choice: str) -> list:
    if choice == SHOW_ATTENTION:
        return [l for l in links if l.broken or l.warnings]
    if choice == SHOW_CARRYING:
        return [l for l in links if l.flags]
    return list(links)


HOW = {"removed": "removed", "edited": "edited", "ended": "ended", "corrected": "corrected", "replaced": "replaced"}


def past_section(past: list) -> None:
    if not past:
        return
    with st.expander(f"Past links ({len(past)})", icon=":material/history:"):
        st.caption("Links that are no longer current. They are kept with their history; none is ever deleted.")
        for p in past:
            then = f" by M{p.replaced_by}" if p.replaced_by else ""
            st.markdown(f"- **{ui.plain(p.dependent)}** depended on **{ui.plain(p.upstream_value)}** for its "
                        f"{ui.plain(p.type)} ({_where(p.scope)}) · M{p.memory_id} · {HOW.get(p.how, p.how)}{then} on "
                        f"{ui.plain(str(p.ended_at or 'an unknown date').replace('T', ' '))}")
            if p.explanation:
                st.caption(ui.plain(p.explanation))
