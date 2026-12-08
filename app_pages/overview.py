"""Home: a personal workspace. A welcome written from the real counts, recent changes told as
sentences, and what is waiting for you. Every number is read from the selected database; an empty
database shows an empty state, never sample values."""
from datetime import datetime

import altair as alt
import pandas as pd
import streamlit as st

from memorymesh.memory import open_reviews
from memorymesh.normalize import attribute_label
from ui import components as ui
from ui import state
from ui.theme import DECISION_ORDER, DECISION_PHRASES

# Colours come from the active theme's chartCategoricalColors, which list the decision colours in
# DECISION_ORDER: charts follow Light / Dark exactly like the badges do.
DECISION_SCALE = alt.Scale(domain=DECISION_ORDER)


def greeting() -> str:
    hour = datetime.now().hour
    return "Good morning" if hour < 12 else "Good afternoon" if hour < 18 else "Good evening"


def plural(n: int, word: str) -> str:
    return f"{n} {word}{'' if n == 1 else 's'}"


conn = state.conn()
counts = {r["status"]: r["n"] for r in conn.execute("SELECT status, COUNT(*) AS n FROM memories GROUP BY status")}
total = sum(counts.values())
entities = conn.execute("SELECT COUNT(DISTINCT entity_id) FROM memories").fetchone()[0]
sources = conn.execute("SELECT COUNT(*) FROM sources").fetchone()[0]
waiting = counts.get("pending_review", 0)
historical = counts.get("historical", 0) + counts.get("corrected", 0)

if total == 0:
    lede = ("Nothing is remembered yet. Write something down and MemoryMesh will show you what it would "
            "change before it keeps it.")
else:
    lede = (f"MemoryMesh is holding **{total} {'memory' if total == 1 else 'memories'}** about "
            f"**{plural(entities, 'subject')}**, from **{plural(sources, 'source')}**. "
            f"{historical} of them {'is' if historical == 1 else 'are'} history: kept, never overwritten. ")
    lede += (f"**{waiting} {'is' if waiting == 1 else 'are'} waiting for you.**" if waiting
             else "Nothing is waiting for you.")
ui.page_header("Home", f"{greeting()}.", lede, art="conflict-resolution")
ui.flow_strip([
    ("edit_note", "Add", "Write what you know in plain words. MemoryMesh reads the facts in it."),
    ("compare_arrows", "Detect", "Each fact is compared with what is already remembered about that subject."),
    ("rule", "Decide", "Replace, modify, coexist, reject, or hold for your review, with the reason shown."),
    ("history", "Keep history", "Older values stay as history. Nothing is silently overwritten."),
])
st.space("small")

ui.stat_grid([
    ("Total memories", total, "Every fact ever recorded, in any status.", "memory"),
    ("Active", counts.get("active", 0), "Facts MemoryMesh currently believes.", "check_circle"),
    ("Historical", historical, "Facts that were true before, or were corrected. Kept, never deleted.", "history"),
    ("Open reviews", waiting, "Claims waiting for a human decision.", "rate_review"),
    ("Entities", entities, "Distinct things that memories are about.", "category"),
    ("Sources", sources, "People or systems that provided information.", "source"),
])

st.divider()

if total == 0:
    ui.empty_state("Memory is empty",
                   "Start with **Add something to remember**, or switch to the **Demo sandbox** in the sidebar "
                   "and load the demo scenario from *Data controls*.", icon="auto_stories")
    st.page_link("app_pages/capture.py", label="Add something to remember", icon=":material/edit_note:")
    st.stop()

main, aside = st.columns([5, 3], gap="large")

with main:
    ui.section("Recently", "The latest things MemoryMesh decided, newest first.")
    recent = conn.execute(
        "SELECT d.*, o.text, o.observed_at, e.name AS entity_name, m.attribute, m.scope, m.value "
        "FROM decisions d LEFT JOIN observations o ON o.id = d.observation_id "
        "LEFT JOIN memories m ON m.id = d.memory_id LEFT JOIN entities e ON e.id = m.entity_id "
        "ORDER BY d.id DESC LIMIT 5").fetchall()
    for d in recent:
        ui.decision_item(d)
        st.space("small")

    decisions = pd.DataFrame(
        [dict(r) for r in conn.execute(
            "SELECT d.decision, substr(COALESCE(o.observed_at, d.created_at), 1, 10) AS day "
            "FROM decisions d LEFT JOIN observations o ON o.id = d.observation_id")],
        columns=["decision", "day"])
    ui.section("Memory activity", "Decisions on each day information arrived, by what each one did. "
                                  "Only days with activity are shown.")
    activity = alt.Chart(decisions).mark_bar(cornerRadiusTopLeft=2, cornerRadiusTopRight=2).encode(
        x=alt.X("day:O", title=None, axis=alt.Axis(labelAngle=0)),
        y=alt.Y("count():Q", title="Decisions", axis=alt.Axis(tickMinStep=1)),
        color=alt.Color("decision:N", scale=DECISION_SCALE, title=None, legend=alt.Legend(orient="bottom")),
        tooltip=[alt.Tooltip("day:O", title="Received"), alt.Tooltip("decision:N", title="Decision"),
                 alt.Tooltip("count():Q", title="Decisions")])
    st.altair_chart(activity, height=240, alt="Number of memory decisions per day, by decision type")

with aside:
    ui.section("Waiting for you", "Conflicts MemoryMesh would not guess about.")
    pending = open_reviews(conn)
    if not pending:
        st.markdown(":green[:material/task_alt:] Nothing to review. Memory is consistent.")
    for item in pending[:4]:
        with st.container(border=True):
            scope = f" in *{ui.plain(item['scope'])}*" if item["scope"] != "general" else ""
            st.markdown(f"**{ui.plain(item['entity_name'])} · {attribute_label(item['attribute'])}**{scope}: "
                        f"is it now **{ui.plain(item['value'])}**?")
            st.caption(f"{ui.status_pill('pending_review')} M{item['id']} · *“{ui.plain(item['observation_text'])}”*")
    if pending:
        st.page_link("app_pages/intelligence.py", label=f"Review {plural(len(pending), 'item')}",
                     icon=":material/arrow_forward:")

    st.space("medium")
    ui.section("How new information was handled")
    split = alt.Chart(decisions).mark_bar(cornerRadiusEnd=2).encode(
        y=alt.Y("decision:N", sort=DECISION_ORDER, title=None,
                axis=alt.Axis(labelExpr="datum.value")),
        x=alt.X("count():Q", title=None, axis=alt.Axis(tickMinStep=1)),
        color=alt.Color("decision:N", scale=DECISION_SCALE, legend=None),
        tooltip=[alt.Tooltip("decision:N", title="Decision"), alt.Tooltip("count():Q", title="Decisions")])
    st.altair_chart(split, height=190, alt="Number of memory decisions of each type")
    st.caption(" · ".join(f"**{k}** {v}" for k, v in DECISION_PHRASES.items()))

    st.space("medium")
    ui.section("Go to")
    st.page_link("app_pages/capture.py", label="Add something to remember", icon=":material/edit_note:")
    st.page_link("app_pages/ask.py", label="Ask about what you remember", icon=":material/forum:")
    st.page_link("app_pages/timeline.py", label="See how things changed", icon=":material/timeline:")
    st.page_link("app_pages/graph.py", label="Explore connections", icon=":material/hub:")
