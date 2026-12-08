"""Your archive: search and filter every memory, read it as a list or a table, then open one to see
its evidence."""
import streamlit as st

from memorymesh import db
from memorymesh.normalize import attribute_label
from ui import components as ui
from ui import impact, state
from ui.theme import STATUS_LABELS

LIST_LIMIT = 30

conn = state.conn()
ui.page_header("Remember", "Everything *you've kept*",
               "Every memory MemoryMesh holds, current and past. Nothing is overwritten: old values stay "
               "here as history, each with the words it came from.", art="memory-timeline")

attributes = [r[0] for r in conn.execute("SELECT DISTINCT attribute FROM memories ORDER BY attribute")]
source_names = [r[0] for r in conn.execute("SELECT name FROM sources ORDER BY name")]

search = st.text_input("Search values, subjects or original text", icon=":material/search:",
                       placeholder="Python, Server A, migrated…")
c1, c2, c3, c4 = st.columns([1, 1, 1, 2], vertical_alignment="bottom")
entity = c1.selectbox("Entity", ["All"] + db.entity_names(conn))
attribute = c2.selectbox("Attribute", ["All"] + attributes,
                         format_func=lambda a: a if a == "All" else attribute_label(a))
source = c3.selectbox("Source", ["All"] + source_names)
statuses = c4.multiselect("Status", list(STATUS_LABELS), default=["active", "historical", "pending_review"],
                          format_func=STATUS_LABELS.get)

sql, params = db.MEMORY_SELECT + " WHERE 1 = 1", []
if search:
    sql += " AND (m.value LIKE ? OR e.name LIKE ? OR o.text LIKE ? OR m.attribute LIKE ?)"
    params += [f"%{search}%"] * 4
if entity != "All":
    sql += " AND e.name = ?"
    params.append(entity)
if attribute != "All":
    sql += " AND m.attribute = ?"
    params.append(attribute)
if source != "All":
    sql += " AND s.name = ?"
    params.append(source)
if statuses:
    sql += f" AND m.status IN ({','.join('?' * len(statuses))})"
    params += statuses
rows = conn.execute(sql + " ORDER BY m.id", params).fetchall()

if not rows:
    ui.empty_state("No memories match", "Change the search or the filters above.", icon="search_off")
    st.stop()

heading, view_col = st.columns([3, 1], vertical_alignment="bottom")
heading.caption(f"{len(rows)} {'MEMORY' if len(rows) == 1 else 'MEMORIES'} · ~ after a date: none was written, "
                "the date received was used")
view = view_col.segmented_control("View", ["List", "Table"], default="List", key="library_view",
                                  format_func=impact.marked("library_view", str, "List"),
                                  label_visibility="collapsed")

if view == "Table":
    st.dataframe(ui.memories_frame(rows), hide_index=True, alt="Memories matching the filters")
else:
    for r in rows[:LIST_LIMIT]:
        mark, body = st.columns([1, 14], gap="small")
        mark.markdown(f":gray[M{r['id']}]")
        scope = f" *({ui.plain(r['scope'])})*" if r["scope"] != "general" else ""
        body.markdown(f"**{ui.plain(r['entity_name'])}** · {attribute_label(r['attribute'])}{scope} = "
                      f"**{ui.plain(r['value'])}**  "
                      f"{ui.status_pill(r['status'])}")
        body.caption(f"{ui.valid_period(r)} · from {ui.plain(r['source_name'])} · *“{ui.plain(r['observation_text'])}”*")
    if len(rows) > LIST_LIMIT:
        st.caption(f"Showing the first {LIST_LIMIT}. Narrow the filters, or switch to Table to see all {len(rows)}.")

st.divider()
chosen = st.selectbox("Inspect evidence for", [f"M{r['id']}" for r in rows])
ui.evidence_panel(conn, int(chosen[1:]))
