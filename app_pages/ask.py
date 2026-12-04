"""Ask about what you remember: plain-English questions answered only from stored memory, with
citations and the evidence behind each one."""
import streamlit as st

from memorymesh import demo, llm
from memorymesh.retrieval import ask
from ui import components as ui
from ui import state

LAST_ANSWER_KEY = "ask_last_answer"

conn = state.conn()
ui.page_header("Understand", "Ask about *what you remember*",
               "Answers come only from memory, and say which memories they used ([M3] is memory 3). "
               "When memory does not know, MemoryMesh says so instead of guessing.")

ask_col, _ = st.columns([3, 1])
with ask_col:
    examples = [q["question"] for q in demo.load_questions()]
    picked = st.pills("Try a question", examples, key="ask_example")
    question = st.text_input("Your question", value=picked or "",
                             placeholder="What Python version does Server A use in production?")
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
            st.caption("MEMORIES USED")
            st.dataframe(ui.memories_frame(answer.facts), hide_index=True, alt="Memories the answer is based on")
        with st.expander("How the question was understood", icon=":material/psychology:"):
            st.json(answer.query.__dict__)
    with evidence:
        if answer.facts:
            cited = [f"M{r['id']}" for r in answer.facts]
            chosen = st.selectbox("Inspect the evidence for", cited, key="ask_evidence")
            ui.evidence_panel(conn, int(chosen[1:]))
        else:
            st.caption("No memory was used, so there is no evidence to show.")
