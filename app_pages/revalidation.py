"""Impact & revalidation: which memories may be out of date because something they depend on changed,
why, by which path, and which were confirmed again since. Dependency intelligence workspace only.

Everything comes from one dependency_impact.trace() of this workspace's database: the same traversal that
flags memories for the graph, the support labels and Ask, plus the memories a change reached that were
confirmed at or after it. 'Revalidated' is worked out from the stored evidence and review decisions every
time; it is never stored.

Three actions, each saved inside state.write_connection():
  * "Still true" (Stage 4D-2) on a flagged memory's card confirms it is still correct, through ui/still_true.py
    and memorymesh/revalidation.py;
  * "It changed" (Stage 4D-3) records a current value's new value, from a flagged memory's card or from
    "Report a change", through ui/it_changed.py and memorymesh/it_changed.py, and shows what it flags (forecast
    first, then the actual result). Dependent memories are never rewritten.
  * "Review later" (Stage 4D-4) on a flagged memory's card marks it to come back to, through ui/review_later.py
    and memorymesh/review_later.py. It writes only the review_deferrals table (schema version 1): the memory
    stays flagged and counted, and nothing about it changes. On a version-0 database it is not offered.
A card shows one form at a time: while any form is open for a memory, only that one is drawn. Those are the
only writes this page can make; showing the page writes nothing.
"""
import streamlit as st

from memorymesh import review_later as rl
from memorymesh.dependency_impact import assess_memories, change_outcomes, trace
from memorymesh.normalize import attribute_label
from ui import components as ui
from ui import state
from ui import it_changed
from ui import review_later
from ui import still_true


def plural(n: int, word: str, many: str = "") -> str:
    return f"{n} {word if n == 1 else (many or word + 's')}"


def when(stamp) -> str:
    return ui.plain(str(stamp).replace("T", " ")) if stamp else "unknown"


def where(scope: str) -> str:
    return "" if scope == "general" else f" ({ui.plain(scope)})"


def path_line(path, dependency_ids, hops) -> str:
    links = ", ".join(f"M{i}" for i in dependency_ids)
    return (f"**Path:** {' → '.join(ui.plain(name) for name in path)} · {plural(hops, 'hop')} "
            f"(dependency {'link' if len(dependency_ids) == 1 else 'links'} {links})")


def links() -> None:
    ui.section("Go to")
    st.page_link("app_pages/dependency_overview.py", label="Dependency overview", icon=":material/account_tree:")
    st.page_link("app_pages/graph.py", label="Dependency graph", icon=":material/hub:")
    st.page_link("app_pages/capture.py", label="Add or link subjects", icon=":material/add_link:")
    st.page_link("app_pages/ask.py", label="Ask about dependencies", icon=":material/forum:")


def unwatched_list(items) -> None:
    if items:
        with st.expander(f"Changes no dependency link watches ({len(items)})", icon=":material/visibility_off:"):
            st.caption("These values changed, but no link relies on them (another subject, another attribute "
                       "or another environment), so they cannot affect a dependent memory.")
            for o in items:
                st.markdown(f"- {ui.plain(o.change.describe())}")


still_true.wait_for_save()          # a save still running in a run a further click stopped
it_changed.wait_for_save()          # the same for a change
review_later.wait_for_save()        # and for a deferral or a reopening
conn = state.conn()
result = trace(conn)
outcomes = change_outcomes(result)
active = conn.execute("SELECT COUNT(*) FROM memories WHERE status = 'active'").fetchone()[0]
watched = [o for o in outcomes if o.category != "unwatched"]
unwatched = [o for o in outcomes if o.category == "unwatched"]
flagged_ids = list(dict.fromkeys(i.memory_id for i in result.impacts))          # first-seen order
revalidated_ids = list(dict.fromkeys(r.memory_id for r in result.revalidated))
support = assess_memories(conn, flagged_ids) if flagged_ids else {}
deferrals_ok = rl.available(conn)                     # schema version 1: the review_deferrals table exists
deferral_flags = rl.flag_states(conn, result) if deferrals_ok and flagged_ids else {}

if active == 0:
    lede = "Nothing is stored in this workspace yet, so there is nothing to check."
elif not result.edges:
    lede = "There are no dependency links yet, so no change can make a memory need revalidation."
elif not watched:
    lede = "No value that a dependency link watches has changed yet, so nothing needs revalidation."
elif flagged_ids:
    lede = (f"**{plural(len(flagged_ids), 'memory needs', 'memories need')} revalidation** because something "
            "they depend on changed after they were last confirmed. Nothing has been rewritten: check each one.")
else:
    lede = "Nothing needs revalidation now: every memory a change reached has been confirmed again since."
ui.page_header("Dependency intelligence", "Impact & *revalidation*", lede, art="revalidation")
still_true.outcome_banner(flagged_ids)        # the result of the last "Still true", if any
it_changed.outcome_banner()                   # the result of the last "It changed", if any
review_later.outcome_banner()                 # the result of the last "Review later" / "Review now", if any

# ---------------- states with nothing to trace: explain, no zeros ----------------
if active == 0 or not result.edges or not watched:
    if active == 0:
        ui.empty_state("This workspace is empty", "Load the guided example on the Dependency overview, or add "
                       "facts and link two subjects.", icon="account_tree")
    elif not result.edges:
        ui.empty_state("No dependency links yet", "Revalidation follows links: record that one subject depends "
                       "on another (both must be subjects this workspace knows).", icon="add_link")
    else:
        ui.empty_state("No watched value has changed yet",
                       f"{plural(len(result.edges), 'dependency link')} {'is' if len(result.edges) == 1 else 'are'} "
                       "in place. When a value one of them watches changes, the memories that depend on it are "
                       "listed here with the reason.", icon="published_with_changes")
        unwatched_list(unwatched)
    if active:
        it_changed.report_section(conn)
    links()
    st.stop()

# ---------------- A. the numbers ----------------
with st.container(horizontal=True, gap="large"):
    ui.stat_tile("Need revalidation", len(flagged_ids),
                 "Current memories whose upstream changed after they were last confirmed.")
    ui.stat_tile("Changes responsible", len({id(i.change) for i in result.impacts}),
                 "Distinct upstream changes behind those flags.")
    ui.stat_tile("Impact paths", len(result.impacts),
                 "One per change and memory: a memory flagged by two changes counts twice.")
    ui.stat_tile("Already revalidated", len(revalidated_ids),
                 "Memories a change reached that were confirmed again after it.")

st.divider()
main, aside = st.columns([5, 3], gap="large")

with main:
    # ---------------- B. needs revalidation ----------------
    ui.section("Needs revalidation", "One card per memory, with every change that reaches it.")
    if not flagged_ids:
        st.markdown(":green[:material/task_alt:] Nothing needs revalidation now.")
    elif not deferrals_ok:
        review_later.unavailable_notice(conn)
    for memory_id in flagged_ids:
        impacts = [i for i in result.impacts if i.memory_id == memory_id]
        first = impacts[0]
        label = attribute_label(first.attribute)
        with st.container(border=True):
            st.markdown(f"#### {ui.plain(first.entity)}")
            st.markdown(f"{ui.status_pill('active')} **{label}{where(first.scope)}: {ui.plain(first.value)}** · "
                        f"M{memory_id} · last confirmed {when(first.last_confirmed)}")
            for n, impact in enumerate(impacts, 1):
                if len(impacts) > 1:
                    st.caption(f"REASON {n} OF {len(impacts)}")
                st.markdown(f"**Change:** {ui.plain(impact.change.describe())}")
                st.markdown(path_line(impact.path, impact.dependency_ids, impact.hops))
                st.caption(ui.plain(impact.reason))
            assessment = support.get(memory_id)
            if assessment is not None:
                sources = ", ".join(f"{ui.plain(s.name)} ({s.trust})" for s in assessment.sources) or "none"
                st.markdown(f"{ui.support_badge(assessment.label)} · **Sources:** {sources}")
            st.markdown(f":material/fact_check: **What to check:** is {ui.plain(first.entity)}'s {label}"
                        f"{where(first.scope)} still **{ui.plain(first.value)}**? It counts as revalidated once a "
                        "source that is not unverified confirms it again, or a reviewer accepts it. If it has "
                        "changed, record the new value.")
            flags = deferral_flags.get(memory_id)
            deferral = rl.deferral_status(conn, memory_id, flags, flagged=True) if deferrals_ok else None
            if deferral is not None:
                review_later.status_line(memory_id, deferral)
                review_later.sync(memory_id)
            if st.session_state.get(still_true.OPEN_KEY) == memory_id:      # one form per card
                still_true.action(conn, memory_id)
            elif it_changed.is_open(it_changed.CARD, memory_id):
                it_changed.action(conn, memory_id)
            elif deferral is not None and review_later.is_open(memory_id):
                review_later.action(memory_id, flags, deferral)
            else:
                with st.container(horizontal=True):
                    still_true.action(conn, memory_id)
                    it_changed.action(conn, memory_id)
                    if deferral is not None:
                        review_later.action(memory_id, flags, deferral)

    # ---------------- C. already revalidated ----------------
    ui.section("Already revalidated",
               "MemoryMesh detected the upstream change, and this memory was subsequently confirmed.")
    if not result.revalidated:
        st.caption("No memory has been confirmed again after a change that reached it.")
    for item in result.revalidated:
        with st.container(border=True):
            st.markdown(f"{ui.status_pill('active')} **{ui.plain(item.entity)} · {attribute_label(item.attribute)}"
                        f"{where(item.scope)}: {ui.plain(item.value)}** · M{item.memory_id}")
            st.markdown(f"**Change:** {ui.plain(item.change.describe())}")
            st.markdown(path_line(item.path, item.dependency_ids, item.hops))
            if not item.confirmations:
                st.caption("Confirmed after the change, but no confirming record could be found.")
            for c in item.confirmations:
                if c.kind == "evidence":
                    st.markdown(f":material/verified: Confirmed again by **{ui.plain(c.source)}** "
                                f"({ui.plain(c.trust)}) on {when(c.at)}: *“{ui.plain(c.text)}”*")
                else:
                    st.markdown(f":material/gavel: Accepted by a reviewer on {when(c.at)} "
                                f"({ui.plain(c.decision)}): {ui.plain(c.text)}")
    if result.recorded_after:
        st.caption("RECORDED AFTER THE CHANGE (nothing to revalidate)")
        for item in result.recorded_after:
            st.markdown(f"- **{ui.plain(item.entity)} · {attribute_label(item.attribute)}{where(item.scope)}: "
                        f"{ui.plain(item.value)}** · M{item.memory_id}: recorded on {when(item.recorded_at)}, after "
                        f"{ui.plain(item.change.entity)}'s change, so it already reflects it.")

with aside:
    it_changed.report_section(conn)
    st.space("small")
    # ---------------- D. changes and what they did ----------------
    ui.section("Upstream changes", "Every change a dependency link watches, newest first, and what it did.")
    groups = (("affecting", "Flags memories now"),
              ("revalidated", "Reached memories, all confirmed again since"),
              ("no_impact", "Watched, but nothing it could flag"))
    for category, title in groups:
        items = [o for o in watched if o.category == category]
        if not items:
            continue
        st.caption(title.upper())
        for o in items:
            with st.container(border=True):
                st.markdown(ui.plain(o.change.describe()))
                watchers = ", ".join(f"**{ui.plain(e.downstream)}**" for e in o.watched_by)
                if category == "affecting":
                    detail = f"Flags {', '.join(f'M{i}' for i in dict.fromkeys(x.memory_id for x in o.impacts))}."
                elif category == "revalidated":
                    detail = (f"Reached {', '.join(f'M{i}' for i in dict.fromkeys(r.memory_id for r in o.revalidated))}"
                              ", confirmed again since.")
                elif o.recorded_after:
                    detail = "The facts it reaches were recorded after it."
                else:
                    detail = "The subjects that rely on it have no current facts in that environment to flag."
                st.caption(f"Watched by {watchers}. {detail}")
    unwatched_list(unwatched)
    st.space("small")
    links()
