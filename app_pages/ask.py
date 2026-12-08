"""Ask about what you remember: plain-English questions answered only from stored memory, with
citations and the evidence behind each one. In the Dependency workspace the example questions are about the
guided example's dependencies (demo/dependency_questions.json); the Standard examples are unchanged."""
import streamlit as st

from memorymesh import demo, llm
from memorymesh.dependency_impact import assess_memories, revalidation_reasons
from memorymesh.retrieval import ask
from ui import components as ui
from ui import state

LAST_ANSWER_KEY = "ask_last_answer"

conn = state.conn()
ui.page_header("Understand", "Ask about *what you remember*",
               "Answers come only from memory, and say which memories they used ([M3] is memory 3). "
               "When memory does not know, MemoryMesh says so instead of guessing.", art="ask-retrieval")

ask_col, _ = st.columns([3, 1])
with ask_col:
    if state.using_dependency_workspace():
        examples, example_key = [q["question"] for q in demo.load_dependency_questions()], "ask_example_dependency"
    else:
        examples, example_key = [q["question"] for q in demo.load_questions()], "ask_example"
    picked = st.pills("Try a question", examples, key=example_key)
    question = st.text_input("Your question", value=picked or "",
                             placeholder=("What does App Nimbus depend on?" if state.using_dependency_workspace()
                                          else "What Python version does Server A use in production?"))
    use_ai = st.checkbox("Add an AI-written introduction (the answer itself is not changed)",
                         value=False, disabled=not llm.is_configured())
    if st.button("Ask", type="primary", icon=":material/arrow_upward:") and question.strip():
        # Kept for this session so the evidence below can be inspected without asking again. Stored
        # names, values and sources in the answer are shown literally; the answer's own layout is kept.
        st.session_state[LAST_ANSWER_KEY] = (state.current_store(), question,
                                             ask(conn, question, use_ai=use_ai, escape=ui.plain))

last = st.session_state.get(LAST_ANSWER_KEY)
if last and last[0] == state.current_store():
    _, asked, answer = last
    # Dependency revalidation is worked out once for this page: the table, the reasons and the evidence
    # panel below all use the same result
    reasons = revalidation_reasons(conn) if answer.facts else {}
    st.space("small")
    conversation, evidence = st.columns([3, 2], gap="large")
    with conversation:
        with st.chat_message("user"):
            st.markdown(ui.plain(asked))
        with st.chat_message("assistant", avatar=":material/hub:"):
            st.markdown(answer.text)
            if answer.polished:
                st.caption("Intro written by AI; the facts below are unchanged from memory.")
        if answer.facts:
            # Support is assessed now, from what is stored now; the answer text itself is not changed
            support = assess_memories(conn, [r["id"] for r in answer.facts], reasons)
            st.caption("MEMORIES USED")
            frame = ui.memories_frame(answer.facts)
            frame.insert(2, "Support", [support[r["id"]].label_text if r["id"] in support and support[r["id"]].label
                                        else "Not current" for r in answer.facts])
            st.dataframe(frame, hide_index=True, alt="Memories the answer is based on")
            st.caption("HOW WELL EACH IS SUPPORTED")
            for row in answer.facts:
                if row["id"] in support:
                    st.markdown(f"**M{row['id']}** {ui.support_badge(support[row['id']].label)}")
                    st.markdown(ui.support_reasons(support[row["id"]]))
            st.caption(ui.SUPPORT_RULES_NOTE)
        with st.expander("How the question was understood", icon=":material/psychology:"):
            st.json(answer.query.__dict__)
    with evidence:
        if answer.facts:
            cited = [f"M{r['id']}" for r in answer.facts]
            chosen = st.selectbox("Inspect the evidence for", cited, key="ask_evidence")
            ui.evidence_panel(conn, int(chosen[1:]), revalidation=reasons)
        else:
            st.caption("No memory was used, so there is no evidence to show.")
