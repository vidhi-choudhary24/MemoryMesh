"""MemoryMesh Lite: Streamlit app.

Run from the project folder:
    streamlit run app.py
"""
import sqlite3
from datetime import date, datetime

import pandas as pd
import streamlit as st

from memorymesh import config, db, demo, llm
from memorymesh.graph import build_graph, to_dot
from memorymesh.memory import (REVIEW_CHOICES, UnsafeReviewAction, ingest, open_reviews, resolve_review,
                               review_context)
from memorymesh.normalize import attribute_label
from memorymesh.retrieval import ask

st.set_page_config(page_title="MemoryMesh", page_icon="🧠", layout="wide")

DECISION_COLOURS = {"REPLACE": "blue", "MODIFY": "violet", "COEXIST": "green", "REJECT": "red", "REVIEW": "orange"}
STATUS_ICONS = {"active": "🟢", "historical": "⚪", "corrected": "⚪", "pending_review": "🟠", "rejected": "🔴"}


STORES = {"My memory": config.DB_PATH, "Demo sandbox": config.DEMO_DB_PATH}


@st.cache_resource
def get_conn(path: str):
    return db.connect(path)


# Each confirmation is one-time permission for one database. The actions run in button callbacks
# (before the next script run), where Streamlit allows the confirmation box to be unticked again.
RESET_CONFIRM_KEYS = {"My memory": "confirm_reset_my_memory", "Demo sandbox": "confirm_reset_demo_sandbox"}
DEMO_CONFIRM_KEY = "confirm_demo_replay"
SIDEBAR_MESSAGE_KEY = "sidebar_message"


def _reset_store(conn, store_name: str, confirm_key: str) -> None:
    try:
        db.reset(conn)
        st.session_state[SIDEBAR_MESSAGE_KEY] = ("success", f"Memory cleared in {store_name.lower()}.")
    except sqlite3.Error as exc:            # e.g. the database is locked: nothing was deleted
        st.session_state[SIDEBAR_MESSAGE_KEY] = ("error", f"Memory was NOT cleared in {store_name.lower()}: {exc}")
    finally:
        st.session_state[confirm_key] = False      # every attempt needs a fresh confirmation


def _replay_demo(conn) -> None:
    try:
        events = demo.replay(conn)
        st.session_state[SIDEBAR_MESSAGE_KEY] = ("success",
                                                 f"Demo loaded into the sandbox: {len(events)} events replayed.")
    except (sqlite3.Error, demo.UnsafeDemoTarget) as exc:     # the replay guard refused, or the database failed
        st.session_state[SIDEBAR_MESSAGE_KEY] = ("error", f"The demo was NOT loaded: {exc}")
    finally:
        st.session_state[DEMO_CONFIRM_KEY] = False


def badge(decision: str, sub_type: str = "") -> str:
    colour = DECISION_COLOURS.get(decision, "gray")
    extra = f" · {sub_type.replace('_', ' ')}" if sub_type else ""
    return f":{colour}-background[**{decision}**{extra}]"


def memories_frame(rows) -> pd.DataFrame:
    return pd.DataFrame([{
        "ID": f"M{r['id']}", "Status": f"{STATUS_ICONS.get(r['status'], '')} {r['status']}",
        "Entity": r["entity_name"], "Attribute": attribute_label(r["attribute"]), "Scope": r["scope"],
        "Value": r["value"],
        "Valid from": (r["valid_from"] + (" ~" if r["valid_from_approx"] else "")) if r["valid_from"] else "unknown",
        "Valid to": r["valid_to"] or "", "Source": r["source_name"], "Sources": r["evidence_count"],
        "Recorded": (r["recorded_at"] or "")[:10],
    } for r in rows])


# ---------------- Sidebar ----------------
with st.sidebar:
    st.title("🧠 MemoryMesh")
    st.caption("Conflict-aware long-term memory")
    store = st.radio("Database", list(STORES), horizontal=True, key="store",
                     help="The demo runs in its own sandbox database, separate from your memories.")
    using_demo = store == "Demo sandbox"
    conn = get_conn(str(STORES[store]))
    if using_demo:
        st.info("You are viewing the **demo sandbox**, not your own memories.", icon="🧪")
    page = st.radio("Go to", ["Dashboard", "Add Memory", "Memory Explorer", "Conflict Centre",
                              "Memory Timeline", "Memory Graph", "Ask MemoryMesh"])
    st.divider()
    if llm.is_configured():
        st.success(f"AI connected · {config.GEMINI_MODEL}", icon="✅")
    else:
        st.warning("No API key: the simple rule-based extractor will be used.", icon="⚠️")
    st.caption(f"Extraction mode: **{config.EXTRACTION_MODE}** · Database: `{STORES[store].name}`")
    st.divider()
    st.subheader("Demo")
    if not using_demo:
        st.caption("The demo runs in a separate **Demo sandbox** database. Switch to it above to load "
                   "the demo; your own memories are never touched.")
    else:
        confirm_demo = st.checkbox("I want to wipe the demo sandbox and replay the demo", key=DEMO_CONFIRM_KEY)
        st.button("▶ Load demo scenario", width="stretch", disabled=not confirm_demo,
                  help="Wipes the demo sandbox only and replays the 13 scripted demo events (no AI needed).",
                  on_click=_replay_demo, args=(conn,))
    reset_key = RESET_CONFIRM_KEYS[store]
    confirm = st.checkbox(f"I want to delete all memories in {store.lower()}", key=reset_key)
    st.button("🗑 Reset memory", width="stretch", disabled=not confirm,
              on_click=_reset_store, args=(conn, store, reset_key))
    message = st.session_state.pop(SIDEBAR_MESSAGE_KEY, None)
    if message:
        (st.success if message[0] == "success" else st.error)(message[1])


# ---------------- A. Dashboard ----------------
if page == "Dashboard":
    st.header("Dashboard")
    counts = {r["status"]: r["n"] for r in conn.execute("SELECT status, COUNT(*) AS n FROM memories GROUP BY status")}
    total = sum(counts.values())
    cols = st.columns(5)
    cols[0].metric("Total memories", total)
    cols[1].metric("Active", counts.get("active", 0))
    cols[2].metric("Historical", counts.get("historical", 0) + counts.get("corrected", 0))
    cols[3].metric("Open reviews", counts.get("pending_review", 0))
    cols[4].metric("Rejected", counts.get("rejected", 0))

    if total == 0:
        st.info("Memory is empty. Add a memory, or switch to the **Demo sandbox** in the sidebar and "
                "load the demo scenario.")
    else:
        left, right = st.columns([2, 1])
        with right:
            st.subheader("Decisions made")
            by_decision = pd.DataFrame(conn.execute(
                "SELECT decision AS Decision, COUNT(*) AS Count FROM decisions GROUP BY decision").fetchall(),
                columns=["Decision", "Count"]).set_index("Decision")
            st.bar_chart(by_decision)
        with left:
            st.subheader("Recent decisions")
            for d in conn.execute("SELECT d.*, o.text, o.observed_at FROM decisions d "
                                  "LEFT JOIN observations o ON o.id = d.observation_id "
                                  "ORDER BY d.id DESC LIMIT 8"):
                with st.container(border=True):
                    st.markdown(f"{badge(d['decision'], d['sub_type'])}  ·  M{d['memory_id']}  ·  "
                                f"{(d['observed_at'] or '')[:10]}  ·  by {d['decided_by']}")
                    st.markdown(f"> {d['text']}")
                    st.caption(d["explanation"])


# ---------------- B. Add Memory ----------------
elif page == "Add Memory":
    st.header("Add Memory")
    st.caption("Write one or two simple sentences. Examples: *Server A uses Python 3.12 in production.* · "
               "*Correction: the migration happened on 2026-05-25.* · *I think Server B runs Python 3.11.*")
    sources = {r["name"]: r["trust_level"] for r in conn.execute("SELECT name, trust_level FROM sources")}
    with st.form("add_memory"):
        text = st.text_area("Information", height=100)
        c1, c2, c3 = st.columns(3)
        source = c1.text_input("Source", value="Me", help="Who or what said this?")
        trust = c2.selectbox("Source trust (new sources only)", ["normal", "verified", "unverified"],
                             help="Used only the first time a source name is seen.")
        received = c3.date_input("Received on", value=date.today())
        mode = st.selectbox("Extraction", ["auto", "llm", "rules"],
                            index=["auto", "llm", "rules"].index(config.EXTRACTION_MODE)
                            if config.EXTRACTION_MODE in ("auto", "llm", "rules") else 0)
        submitted = st.form_submit_button("Add to memory", type="primary")

    if source.strip() in sources:
        st.caption(f"'{source.strip()}' is a known source with trust level **{sources[source.strip()]}**.")

    if submitted:
        observed = received.isoformat() + "T" + datetime.now().strftime("%H:%M:%S")
        with st.spinner("Extracting facts and deciding..."):
            report = ingest(conn, text, source, trust, observed_at=observed, mode=mode)
        if report.warning:
            st.warning(report.warning)
        if report.error:
            st.error(f"Nothing was changed in memory. {report.error}")
        else:
            st.caption(f"Extracted with: **{report.method}**")
            for outcome in report.outcomes:
                c = outcome.claim
                with st.container(border=True):
                    st.markdown(f"### {badge(outcome.decision.decision, outcome.decision.sub_type)}")
                    st.markdown(f"**{c.entity}** · {attribute_label(c.attribute)} · *{c.scope}* = **{c.value}**"
                                f"  (memory M{outcome.memory_id})")
                    st.write(outcome.decision.explanation)
                    with st.expander("Extracted claim (structured)"):
                        st.json(c.__dict__)


# ---------------- C. Memory Explorer ----------------
elif page == "Memory Explorer":
    st.header("Memory Explorer")
    c1, c2, c3 = st.columns([2, 1, 2])
    search = c1.text_input("Search values, entities or original text")
    entity = c2.selectbox("Entity", ["All"] + db.entity_names(conn))
    statuses = c3.multiselect("Status", list(STATUS_ICONS), default=["active", "historical", "pending_review"])
    sql, params = db.MEMORY_SELECT + " WHERE 1 = 1", []
    if search:
        sql += " AND (m.value LIKE ? OR e.name LIKE ? OR o.text LIKE ? OR m.attribute LIKE ?)"
        params += [f"%{search}%"] * 4
    if entity != "All":
        sql += " AND e.name = ?"
        params.append(entity)
    if statuses:
        sql += f" AND m.status IN ({','.join('?' * len(statuses))})"
        params += statuses
    rows = conn.execute(sql + " ORDER BY m.id", params).fetchall()
    if not rows:
        st.info("No memories match.")
    else:
        st.dataframe(memories_frame(rows), hide_index=True)
        st.caption("~ after a date means it was not written in the text (date received was used).")
        chosen = st.selectbox("Show details for", [f"M{r['id']}" for r in rows])
        m = db.get_memory(conn, int(chosen[1:]))
        st.subheader(f"{chosen}: {m['entity_name']} · {attribute_label(m['attribute'])} · {m['scope']} = {m['value']}")
        st.markdown(f"**Status:** {STATUS_ICONS.get(m['status'])} {m['status']}  ·  **Valid:** "
                    f"{m['valid_from'] or 'unknown'} → {m['valid_to'] or 'now'}  ·  **Learned:** {m['recorded_at']}")
        st.markdown(f"**Original text:** > {m['observation_text']}")
        st.markdown("**Supported by:** " + ", ".join(db.memory_sources(conn, m["id"])))
        st.markdown("**Decisions about this memory**")
        for d in conn.execute("SELECT * FROM decisions WHERE memory_id = ? OR related_memory_id = ? ORDER BY id",
                              (m["id"], m["id"])):
            st.markdown(f"- {badge(d['decision'], d['sub_type'])} (by {d['decided_by']}): {d['explanation']}")


# ---------------- D. Conflict Centre ----------------
elif page == "Conflict Centre":
    st.header("Conflict Centre")
    pending = open_reviews(conn)
    if not pending:
        st.success("Nothing is waiting for review.")
    for item in pending:
        decision, related = review_context(conn, item["id"])
        with st.container(border=True):
            st.markdown(f"#### M{item['id']} · {item['entity_name']} · {attribute_label(item['attribute'])}"
                        f" · {item['scope']}")
            st.markdown(f"{badge('REVIEW', decision['sub_type'] if decision else '')}  "
                        f"{decision['explanation'] if decision else ''}")
            left, right = st.columns(2)
            with left:
                st.markdown("**New claim (waiting)**")
                st.markdown(f"Value: **{item['value']}**  \nSource: {item['source_name']} ({item['source_trust']})"
                            f"  \nText: *{item['observation_text']}*")
            with right:
                st.markdown("**Current memory**")
                if related is not None:
                    st.markdown(f"Value: **{related['value']}** (M{related['id']}, {related['status']})  \n"
                                f"Source: {related['source_name']} ({related['source_trust']})  \n"
                                f"Text: *{related['observation_text']}*")
                else:
                    st.markdown("_Nothing to compare with._")
            # 'End the current value' only applies to claims that say a value is no longer true
            options = [c for c in REVIEW_CHOICES
                       if c != "end_current" or (decision is not None and decision["sub_type"] == "negated")]
            choice = st.radio("Your decision", options, format_func=REVIEW_CHOICES.get,
                              key=f"choice_{item['id']}")
            note = st.text_input("Note (optional)", key=f"note_{item['id']}")
            if st.button("Save decision", key=f"save_{item['id']}", type="primary"):
                try:
                    result = resolve_review(conn, item["id"], choice, note)
                except UnsafeReviewAction as exc:
                    st.warning(str(exc), icon="⚠️")
                else:
                    st.success(f"{result.decision}: {result.explanation}")
                    st.rerun()


# ---------------- E. Memory Timeline ----------------
elif page == "Memory Timeline":
    st.header("Memory Timeline")
    names = db.entity_names(conn)
    if not names:
        st.info("Memory is empty.")
    else:
        c1, c2 = st.columns(2)
        entity = c1.selectbox("Entity", names)
        attrs = [r["attribute"] for r in conn.execute(
            "SELECT DISTINCT m.attribute FROM memories m JOIN entities e ON e.id = m.entity_id WHERE e.name = ?",
            (entity,))]
        attribute = c2.selectbox("Attribute", attrs, format_func=attribute_label)
        rows = conn.execute(db.MEMORY_SELECT + " WHERE e.name = ? AND m.attribute = ? "
                            "ORDER BY m.scope, COALESCE(m.valid_from, ''), m.id", (entity, attribute)).fetchall()
        for scope in sorted({r["scope"] for r in rows}):
            st.subheader(f"Scope: {scope}")
            for r in [x for x in rows if x["scope"] == scope]:
                why = conn.execute("SELECT * FROM decisions WHERE memory_id = ? ORDER BY id", (r["id"],)).fetchall()
                with st.container(border=True):
                    start = (r["valid_from"] + (" (approx.)" if r["valid_from_approx"] else "")
                             if r["valid_from"] else "unknown")
                    st.markdown(f"{STATUS_ICONS.get(r['status'])} **{r['value']}**  ·  valid **{start}"
                                f" → {r['valid_to'] or 'now'}**"
                                f"  ·  M{r['id']} · {r['status']} · from {r['source_name']}")
                    for d in why:
                        st.caption(f"{d['decision']}/{d['sub_type']} ({d['decided_by']}): {d['explanation']}")
        st.subheader("Change log")
        log = conn.execute(
            """SELECT h.changed_at, h.memory_id, h.change, h.field, h.old_value, h.new_value
               FROM memory_history h JOIN memories m ON m.id = h.memory_id JOIN entities e ON e.id = m.entity_id
               WHERE e.name = ? AND m.attribute = ? ORDER BY h.changed_at, h.id""", (entity, attribute)).fetchall()
        st.dataframe(pd.DataFrame([dict(r) for r in log]), hide_index=True)


# ---------------- F. Memory Graph ----------------
elif page == "Memory Graph":
    st.header("Memory Graph")
    c1, c2 = st.columns(2)
    include = c1.checkbox("Show historical, corrected and rejected memories", value=True)
    entity = c2.selectbox("Entity", ["All"] + db.entity_names(conn))
    graph = build_graph(conn, include_inactive=include, entity=None if entity == "All" else entity)
    if graph.number_of_nodes() == 0:
        st.info("Memory is empty.")
    else:
        st.graphviz_chart(to_dot(graph))
        st.caption("Boxes are entities. Green = active, grey = historical or corrected, orange = waiting for "
                   "review, red = rejected. Dashed arrows point from a new value to the value it replaced.")


# ---------------- G. Ask MemoryMesh ----------------
elif page == "Ask MemoryMesh":
    st.header("Ask MemoryMesh")
    examples = [q["question"] for q in demo.load_questions()]
    picked = st.selectbox("Example questions (from the demo)", [""] + examples)
    question = st.text_input("Your question", value=picked)
    use_ai = st.checkbox("Add an AI-written introduction (the answer itself is not changed)",
                         value=False, disabled=not llm.is_configured())
    if st.button("Ask", type="primary") and question.strip():
        answer = ask(conn, question, use_ai=use_ai)
        with st.container(border=True):
            st.markdown(answer.text)
            if answer.polished:
                st.caption("Intro written by AI; the facts below are unchanged from memory.")
        if answer.facts:
            st.markdown("**Memories used**")
            st.dataframe(memories_frame(answer.facts), hide_index=True)
        with st.expander("How the question was understood"):
            st.json(answer.query.__dict__)
