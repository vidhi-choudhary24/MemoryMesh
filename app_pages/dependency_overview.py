"""Dependency overview: the home page of the Dependency intelligence workspace.

What this workspace's database holds about dependencies, worked out by memorymesh.dependency_overview
from the same detection the graph and support labels use. The dashboard reads only; the guided example
button below is the page's one write.
Numbers that would mislead are not shown: an empty workspace shows how to start instead of zeros, and
'needs revalidation' is only counted once there is at least one dependency link to follow.

"Load guided example" is offered only while the workspace database holds no rows at
all and dependency_scenario.check_safe_target() (read-only) accepts it, and it loads only through
state.load_dependency_scenario(): a dedicated connection under the app-wide lock, re-checked and copied in
one transaction (see dependency_scenario.load). The click only records a request; the next run loads
before anything else is drawn, so the dashboard below already shows the result, and the button is gone
once the workspace holds data. A load that fails changes nothing and says why; no success is shown.

Interruptions: in Streamlit every st.session_state read or write is a point where a newer click can stop
the run (for example a quick second click on the button). So the outcome of a load is never written to
session state after the load: an attempt record (a plain dict) is stored BEFORE loading, and the loader's
result is written into that dict, which is ordinary Python and cannot be interrupted. The next run reads
it, shows what really happened, and ignores any further click of this session. Streamlit may also start
the next run while the interrupted one is still inside the loader (fast reruns): a run that finds this
session's attempt still loading waits for it (ordinary Python, at most LOAD_WAIT_SECONDS) and reports its
outcome instead of starting a second load that the loader would refuse. The outcome stays on the
overview for MESSAGE_SECONDS (and is shown at least once), so a burst of clicks, each replacing the
screen with a new run, cannot make the message disappear before it is read.
"""
import sqlite3
import time

import streamlit as st

from memorymesh import dependency_overview, dependency_scenario
from memorymesh.normalize import attribute_label
from ui import components as ui
from ui import state

RECENT_CHANGES = 6                      # the newest relevant changes listed; the rest are counted
LOAD_REQUEST_KEY = "dependency_example_requested"   # set by the button; handled once at the top of a run
ATTEMPT_KEY = "dependency_example_attempt"          # this session's last load: {"state", "text", "at", "shown"}
MESSAGE_SECONDS = 15                                # how long the outcome stays on the overview
LOAD_WAIT_SECONDS = 60                              # how long a run waits for this session's load in progress
# Every failure of state.load_dependency_scenario() that leaves the database unchanged
LOAD_FAILURES = (dependency_scenario.UnsafeScenarioTarget, state.WorkspaceConfigError, RuntimeError,
                 sqlite3.Error, OSError)


def plural(n: int, word: str, many: str = "") -> str:
    return f"{n} {word if n == 1 else (many or word + 's')}"


def names(items) -> str:
    return ", ".join(f"**{ui.plain(name)}**" for name in items)


def request_example() -> None:
    """on_click of 'Load guided example': record the request; the next run does the loading."""
    st.session_state[LOAD_REQUEST_KEY] = True


def load_example() -> None:
    """Load the guided example through the app's one safe loader, recording the outcome in an attempt
    record that a Streamlit interruption cannot lose (see the module notes)."""
    previous = st.session_state.get(ATTEMPT_KEY)
    deadline = time.time() + LOAD_WAIT_SECONDS
    while previous is not None and previous["state"] == "loading" and time.time() < deadline:
        time.sleep(0.05)            # an earlier run of this session is still loading: wait for its outcome
    if previous is not None and previous["state"] == "loaded":
        return                      # a click queued while this session's load ran: already done, ignore it
    attempt = {"state": "loading", "text": "", "at": 0.0, "shown": False}
    st.session_state[ATTEMPT_KEY] = attempt          # stored before loading: an interruption here loads nothing
    try:
        result = state.load_dependency_scenario()    # no Streamlit call inside: runs to its end
    except LOAD_FAILURES as exc:
        attempt.update(state="failed", at=time.time(), text=f"The guided example was NOT loaded, and nothing "
                                                             f"was changed: {str(exc).rstrip('. ')}.")
        return
    except BaseException:
        attempt.update(state="failed", at=time.time(), shown=True)    # unexpected: Streamlit shows the error
        raise
    flagged = ", ".join(f"M{i}" for i in result.flagged) or "nothing"
    attempt.update(state="loaded", at=time.time(), text=f"Guided example loaded into the Dependency workspace: {result.memories} "
                                        f"memories; {flagged} {'needs' if len(result.flagged) == 1 else 'need'} "
                                        "revalidation (the reasons are below). Your memory and the demo sandbox "
                                        "were not touched.")


def example_outline() -> str:
    """What the guided example holds, read from the scenario itself (dependency_scenario), never retyped."""
    notes = "\n".join(f"  - *{ui.plain(text)}*" for _, text, *_ in dependency_scenario.NOTES)
    links = "\n".join(f"  - {ui.plain(dependent)} depends on {ui.plain(upstream)}'s Python version"
                      f"{f' ({ui.plain(scope)} only)' if scope else ''}"
                      for _, dependent, upstream, scope in dependency_scenario.DEPENDENCIES)
    return (f"- What is known:\n{notes}\n- How they depend on each other:\n{links}\n"
            f"- Then: *{ui.plain(dependency_scenario.UPSTREAM_CHANGE[1])}*")


def refusal(conn) -> str:
    """Why the guided example cannot be loaded here ('' when it can). The loader's own read-only check, so
    the button is offered exactly when the loader would accept this database."""
    try:
        dependency_scenario.check_safe_target(conn)
    except dependency_scenario.UnsafeScenarioTarget as exc:
        return str(exc)
    return ""


conn = state.conn()
if st.session_state.pop(LOAD_REQUEST_KEY, False):
    with st.spinner("Loading the guided example into the Dependency workspace…"):
        load_example()
s = dependency_overview.summary(conn)

if s.is_empty:
    lede = ("Record that one subject depends on another. When something upstream changes, MemoryMesh marks "
            "what may need revalidating, explains why, and never rewrites it for you.")
elif not s.has_links:
    lede = (f"This workspace holds **{plural(s.active_memories, 'current memory', 'current memories')}** but no "
            "dependency links yet, so there is nothing to follow when a value changes.")
else:
    lede = (f"**{plural(s.dependency_links, 'dependency link')}** connect "
            f"**{plural(len(set(s.upstream_subjects) | set(s.downstream_subjects)), 'subject')}**. ")
    lede += (f"**{plural(s.needs_revalidation, 'memory needs', 'memories need')} revalidation** because something "
             "they depend on changed." if s.needs_revalidation
             else "Nothing needs revalidation: no upstream change has reached a memory that was not confirmed since.")
ui.page_header("Dependency intelligence", "Dependency *overview*", lede, art="dependency-graph")
ui.flow_strip([
    ("add_link", "Link", "Record that one subject depends on a value of another."),
    ("change_circle", "Change upstream", "A new value arrives upstream. The old one is kept as history."),
    ("account_tree", "Trace impact", "MemoryMesh follows the links and marks what may be outdated, with the path."),
    ("fact_check", "Revalidate", "Confirm it is still true, record what changed, or review it later."),
])
st.space("small")

attempt = st.session_state.get(ATTEMPT_KEY)
if (attempt is not None and attempt["state"] in ("loaded", "failed")
        and (not attempt["shown"] or time.time() - attempt["at"] < MESSAGE_SECONDS)):
    if attempt["state"] == "loaded":
        st.success(attempt["text"], icon=":material/check_circle:")
    else:
        st.error(attempt["text"], icon=":material/error:")
    attempt["shown"] = True                          # a plain dict: no interruption point

# ---------------- an empty workspace: how to start, no zeros ----------------
if s.is_empty:
    blocked = refusal(conn)
    with st.container(border=True):
        st.markdown("#### :material/account_tree: This workspace is empty")
        st.markdown("It has its own database, separate from your memory and the demo sandbox. Start with the "
                    "guided example, or add your own subjects.")
        example, own = st.columns(2, gap="large")
        with example:
            st.markdown("**The guided example**")
            st.markdown(example_outline())
            st.caption("The dashboard then shows which memories may need revalidating, the path of links that "
                       "reaches each one, and the change responsible. Nothing is rewritten.")
            if blocked:
                st.caption(f"The guided example cannot be loaded here. {ui.plain(blocked)}")
            else:
                st.button("Load guided example", type="primary", icon=":material/play_arrow:",
                          key="load_guided_example", on_click=request_example,
                          help="Loads the example into this Dependency workspace only. It is offered only "
                               "while this workspace is completely empty; nothing is ever overwritten.")
                st.caption("Loaded into the **Dependency intelligence** workspace only. Your memory and the "
                           "demo sandbox are separate databases and are not touched.")
        with own:
            st.markdown("**Or start with your own**")
            st.markdown("1. **Add facts** about the subjects involved, for example *Server Orion uses Python "
                        "3.11 in production.*\n"
                        "2. **Link two subjects**: *App Nimbus depends on Server Orion's Python version.*\n"
                        "3. When an upstream value changes, the dependent subject's facts are marked here for "
                        "revalidation, with the reason.")
            st.page_link("app_pages/capture.py", label="Add or link subjects", icon=":material/add_link:")
    st.stop()

# ---------------- the numbers ----------------
tiles = [("Current memories", s.active_memories,
          "Every memory that is current (active) in this workspace, dependency links included.", "memory"),
         ("Dependency links", s.dependency_links,
          "Current links whose upstream subject is known. Ignored links are not counted.", "link")]
if s.has_links:
    tiles += [("Upstream subjects", len(s.upstream_subjects),
               "Subjects that at least one other subject depends on.", "north"),
              ("Downstream subjects", len(s.downstream_subjects),
               "Subjects that depend on at least one other. A subject in the middle of a chain is both.", "south"),
              ("Need revalidation", s.needs_revalidation,
               "Current memories whose upstream changed after they were last confirmed. Flagged, never "
               "rewritten.", "published_with_changes")]
tiles.append(("Ignored links", len(s.ignored),
              "Dependency records that cannot be followed: a subject depending on itself, or an upstream "
              "nothing is known about.", "link_off"))
ui.stat_grid(tiles)

st.divider()

if not s.has_links:
    ui.empty_state("No dependency links yet",
                   "Revalidation needs at least one link to follow. Link a subject to the one it relies on; "
                   "both must be subjects this workspace knows." +
                   (" The ignored links below cannot be followed." if s.ignored else ""), icon="add_link")
    st.page_link("app_pages/capture.py", label="Add or link subjects", icon=":material/add_link:")

main, aside = st.columns([5, 3], gap="large")

with main:
    if s.has_links:
        ui.section("May need revalidation",
                   "Grouped by subject, closest to the change first. Each memory keeps its value: check it, "
                   "then record what is true now.")
        if not s.affected:
            st.markdown(":green[:material/task_alt:] Nothing needs revalidation. Every memory that depends on a "
                        "changed value was confirmed after the change, or no relevant change has happened.")
        for subject in s.affected:
            with st.container(border=True):
                st.markdown(f"#### {ui.plain(subject.entity)}")
                st.caption(f"{plural(len(subject.memories), 'memory', 'memories')} · "
                           f"{plural(subject.hops, 'link')} from the change")
                for m in subject.memories:
                    where = "" if m.scope == "general" else f" ({ui.plain(m.scope)})"
                    st.markdown(f"{ui.status_pill('active')} **{attribute_label(m.attribute)}{where}: "
                                f"{ui.plain(m.value)}** · M{m.memory_id} · {plural(m.hops, 'hop')}")
                    for reason in m.reasons:
                        st.caption(ui.plain(reason))
        st.page_link("app_pages/graph.py", label="See the dependency graph", icon=":material/hub:")

    if s.ignored:
        ui.section("Ignored links", "Recorded, but they cannot be followed, so they never flag anything.")
        for item in s.ignored:
            st.markdown(f"**{ui.plain(item.entity)}** · {attribute_label(item.attribute)} = "
                        f"**{ui.plain(item.value)}** · M{item.memory_id}")
            st.caption(ui.plain(item.reason))

with aside:
    if s.has_links:
        ui.section("Relevant upstream changes",
                   "Changes to a value at least one link watches, newest first.")
        if not s.changes:
            st.caption("No watched value has changed yet.")
        for c in s.changes[:RECENT_CHANGES]:
            with st.container(border=True):
                st.markdown(ui.plain(c.change.describe()))
                flagged = (f"Flags {', '.join(f'M{i}' for i in c.flagged)} now." if c.flagged
                           else "Flags nothing now.")
                st.caption(f"Watched by {names(c.dependents)}. {flagged}")
        if len(s.changes) > RECENT_CHANGES:
            st.caption(f"…and {plural(len(s.changes) - RECENT_CHANGES, 'older change')}.")

        st.space("small")
        ui.section("Subjects")
        st.markdown(f"**Upstream** (relied on): {names(s.upstream_subjects)}")
        st.markdown(f"**Downstream** (relying): {names(s.downstream_subjects)}")

    st.space("small")
    ui.section("Go to")
    st.page_link("app_pages/graph.py", label="Dependency graph", icon=":material/hub:")
    st.page_link("app_pages/ask.py", label="Ask about dependencies", icon=":material/forum:")
    st.page_link("app_pages/capture.py", label="Add or link subjects", icon=":material/add_link:")
    st.page_link("app_pages/intelligence.py", label="Things to review", icon=":material/rate_review:")
