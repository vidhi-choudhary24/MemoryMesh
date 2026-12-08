"""Things to review (the Intelligence centre): claims waiting for a human decision, explained in plain
language, with the formal decision details kept. Every choice goes through resolve_review(), which
refuses unsafe actions before anything is written."""
import sqlite3

import streamlit as st

from memorymesh.memory import REVIEW_CHOICES, UnsafeReviewAction, open_reviews, resolve_review, review_context
from memorymesh.normalize import attribute_label
from ui import components as ui
from ui import state

conn = state.conn()
pending = open_reviews(conn)
ui.page_header("Understand", "Things *to review*",
               "When new information conflicts with what is known and the evidence does not settle it, "
               "MemoryMesh does not guess. It keeps both sides here until you decide.", art="revalidation")

if not pending:
    st.success("Nothing is waiting for review. Memory is consistent.", icon=":material/task_alt:")

for item in pending:
    decision, related = review_context(conn, item["id"])
    with st.container(border=True):
        st.caption(f"M{item['id']} · {ui.plain(item['entity_name'].upper())} · {attribute_label(item['attribute']).upper()}"
                   f" · {ui.plain(item['scope'].upper())}")
        said = f"#### {ui.plain(item['source_name'])} says **{ui.plain(item['value'])}**"
        st.markdown(f"{said}; memory says **{ui.plain(related['value'])}**." if related is not None else f"{said}.")
        st.markdown(f"{ui.decision_badge('REVIEW', decision['sub_type'] if decision else '')}  "
                    f":gray[{ui.plain(decision['explanation']) if decision else ''}]")

        new_side, old_side = st.columns(2, gap="large")
        with new_side:
            st.caption("WHAT WAS JUST SAID")
            st.markdown(f"### {ui.plain(item['value'])}")
            st.markdown(f"From **{ui.plain(item['source_name'])}** (trust: {item['source_trust']})  \n"
                        f"Would be valid: {ui.valid_period(item)}  \n:gray[*“{ui.plain(item['observation_text'])}”*]")
        with old_side:
            st.caption("WHAT MEMORY SAYS NOW")
            if related is not None:
                st.markdown(f"### {ui.plain(related['value'])}")
                st.markdown(f"M{related['id']}, {related['status']} · from **{ui.plain(related['source_name'])}** "
                            f"(trust: {related['source_trust']})  \nValid: {ui.valid_period(related)}  \n"
                            f":gray[*“{ui.plain(related['observation_text'])}”*]")
            else:
                st.markdown(":gray[*Nothing to compare with.*]")

        # 'End the current value' only applies to claims that say a value is no longer true
        options = [c for c in REVIEW_CHOICES
                   if c != "end_current" or (decision is not None and decision["sub_type"] == "negated")]
        choice = st.radio("What should MemoryMesh believe?", options, format_func=REVIEW_CHOICES.get,
                          key=f"choice_{item['id']}")
        note = st.text_input("Note (optional)", key=f"note_{item['id']}",
                             placeholder="Why you decided this, for the record")
        if st.button("Save decision", key=f"save_{item['id']}", type="primary", icon=":material/gavel:"):
            store = state.current_store()
            try:
                # Under the app's write lock, on a dedicated connection: the 'still waiting for review' and
                # safety checks and the decision are one operation, so two reviewers cannot both resolve it
                with state.write_connection(store) as writer:
                    result = resolve_review(writer, item["id"], choice, note)
            except UnsafeReviewAction as exc:
                st.warning(str(exc), icon=":material/warning:")
            except (sqlite3.Error, ValueError) as exc:
                # resolve_review() writes in one transaction, which SQLite rolls back when it fails
                st.error(f"Nothing was saved: {str(exc).rstrip('. ')}. This item was not changed.",
                         icon=":material/error:")
            else:
                st.success(f"{result.decision}: {ui.plain(result.explanation)}")
                st.rerun()
