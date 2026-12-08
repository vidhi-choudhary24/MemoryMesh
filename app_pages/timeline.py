"""How things changed: one subject's attribute over time, per environment, oldest first, with the
reason for every change and the full change log."""
import pandas as pd
import streamlit as st

from memorymesh import db
from memorymesh.normalize import attribute_label
from ui import components as ui
from ui import state
from ui.theme import DECISION_PHRASES

conn = state.conn()
ui.page_header("Remember", "How things *changed*",
               "Pick a subject and what you want to follow. Each value appears when it became true; when "
               "something newer arrived, the older value was kept and closed, never erased.", art="memory-timeline")

names = db.entity_names(conn)
if not names:
    ui.empty_state("Memory is empty", "Add something to remember first; its history will appear here.",
                   icon="timeline")
    st.stop()

c1, c2, _ = st.columns([1, 1, 1])
entity = c1.selectbox("Entity", names)
attrs = [r["attribute"] for r in conn.execute(
    "SELECT DISTINCT m.attribute FROM memories m JOIN entities e ON e.id = m.entity_id WHERE e.name = ?",
    (entity,))]
attribute = c2.selectbox("Attribute", attrs, format_func=attribute_label)
rows = conn.execute(db.MEMORY_SELECT + " WHERE e.name = ? AND m.attribute = ? "
                    "ORDER BY m.scope, COALESCE(m.valid_from, ''), m.id", (entity, attribute)).fetchall()

for scope in sorted({r["scope"] for r in rows}):
    st.space("small")
    ui.section(f"{ui.plain(entity)} · {attribute_label(attribute)} · *{ui.plain(scope)}*")
    for r in [x for x in rows if x["scope"] == scope]:
        why = conn.execute("SELECT * FROM decisions WHERE memory_id = ? ORDER BY id", (r["id"],)).fetchall()
        when, body = st.columns([1, 5], gap="medium")
        when.markdown(f"**{(r['valid_from'] or '—')[:10]}**")
        with body:
            st.markdown(f"{ui.status_pill(r['status'])} **{ui.plain(r['value'])}**  ·  valid **{ui.valid_period(r)}**"
                        f"  ·  M{r['id']} · from {ui.plain(r['source_name'])}")
            for d in why:
                phrase = DECISION_PHRASES.get(d["decision"], d["decision"].lower())
                st.caption(f"{phrase[0].upper()}{phrase[1:]}. "
                           f"{ui.decision_badge(d['decision'], d['sub_type'])} ({d['decided_by']}): "
                           f"{ui.plain(d['explanation'])}")

st.divider()
ui.section("Change log", "Every field MemoryMesh ever changed for this attribute, in order.")
log = conn.execute(
    """SELECT h.changed_at, h.memory_id, h.change, h.field, h.old_value, h.new_value
       FROM memory_history h JOIN memories m ON m.id = h.memory_id JOIN entities e ON e.id = m.entity_id
       WHERE e.name = ? AND m.attribute = ? ORDER BY h.changed_at, h.id""", (entity, attribute)).fetchall()
st.dataframe(pd.DataFrame([dict(r) for r in log]), hide_index=True, alt="Change log for the selected attribute")
