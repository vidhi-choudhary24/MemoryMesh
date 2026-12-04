"""Reusable presentation components. Every value shown comes from the caller (the database);
these functions only decide how it looks.

Editorial conventions used across pages:
  * a small kicker line above each title (section name, and the demo marker in the sandbox);
  * a serif display title, with italics only where they add a voice ("Add something *to remember*");
  * a short lede set at a readable measure (about two thirds of the page width);
  * lists separated by space and hairlines rather than stacks of identical cards.
"""
import re

import pandas as pd
import streamlit as st

from memorymesh.normalize import attribute_label

from . import state
from .theme import DECISION_COLOURS, DECISION_ICONS, DECISION_PHRASES, STATUS_COLOURS, STATUS_LABELS

DEMO_MARKER = ":orange-badge[:material/science: Demo sandbox]"

# Showing stored text literally inside Markdown (checked in a browser against Streamlit 1.68):
# - These characters start Markdown or Streamlit syntax anywhere in a line and are backslash-escaped:
#   emphasis (* _ ~), code (`), links, images and colour labels ([ ]), angle-bracket links (<),
#   LaTeX ($), tables (|) and the backslash itself. Ordinary punctuation (. , : ( ) - >) is left alone.
_MD_INLINE = re.compile(r"([\\`*_\[\]<$~|])")
# - Streamlit shortcodes: ':red[..]' colours, ':smile:' emoji and ':material/x:' icons. Each needs a
#   different character escaped to stay literal; ordinary colons ('Note: x', '09:30') are untouched.
_COLOUR = re.compile(r":(?=[A-Za-z][\w-]*\\?\[)")             # escape the opening colon of :red[
_EMOJI = re.compile(r"(:[A-Za-z0-9_+\\-]+):")                 # escape the closing colon of :smile:
_ICON = re.compile(r":material/", re.I)                       # escape the slash of :material/x:
# - Web and email addresses are turned into links by Streamlit whatever is escaped, and a backslash
#   inside one would be shown, so the plain part of an address is left exactly as written and shows its
#   real address. An address stops at the first character that could start Markdown or a shortcode
#   (! [ ] ( ) $ * ` ' " < > | \ ^ { } or a colon not followed by a port number): from there on the text
#   is escaped like any other, so nothing inside an address can become an image, link, colour or icon.
_ADDRESS = re.compile(r"(?:https?://|ftp://|www\.)(?:[\w\-.~/?#%&=+,;@]|:(?=\d))*"
                      r"|[\w.+-]+@[\w-]+(?:\.[\w-]+)+", re.I)
_ADDRESS_END = ".,:;!?*_~)]}>'\"`$|\\"                         # trailing characters are not part of it
# - At the start of a line these would start a heading, list, quote, rule or numbered list. A number
#   only starts a list when '.' or ')' is followed by a space or ends the line ('1. x', not '3.12').
_MD_LINE_START = re.compile(r"^(\s*)([#>+=-]|\d+(?=[.)](?:\s|$)))")


def _escape_text(part: str) -> str:
    part = _MD_INLINE.sub(r"\\\1", part)
    part = _EMOJI.sub(r"\1\\:", part)
    part = _COLOUR.sub(r"\\:", part)
    return _ICON.sub(lambda m: m.group(0)[:-1] + "\\/", part)


def _escape_line(line: str) -> str:
    out, last = [], 0
    for match in _ADDRESS.finditer(line):
        address = match.group(0).rstrip(_ADDRESS_END)
        if not address or "." not in address.split("//")[-1]:
            continue                                   # not a usable address: escaped as ordinary text
        start = match.start()
        out.append(_escape_text(line[last:start]))
        out.append(address)
        last = start + len(address)
    out.append(_escape_text(line[last:]))
    line = "".join(out)
    marker = _MD_LINE_START.match(line)
    if marker:                                         # escape the first marker character ('1.' -> '1\.')
        lead, symbol = marker.groups()
        rest = line[marker.end():]
        line = f"{lead}{symbol}\\{rest}" if symbol[0].isdigit() else f"{lead}\\{symbol}{rest}"
    return line


def plain(text) -> str:
    """Stored text (a note, a question) shown literally inside Markdown: nothing in it becomes an image,
    LaTeX, colour, emoji, icon, heading, list or formatting. Web and email addresses stay clickable and
    show their real address. Line breaks are kept (as Markdown hard line breaks)."""
    text = str(text or "").strip()
    if not text:
        return ""
    lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    # An empty line would end the paragraph (and any emphasis around the text): keep it as a
    # non-breaking space so the blank line still shows
    return "  \n".join(_escape_line(line.rstrip()) if line.strip() else "\u00a0" for line in lines)


def page_header(kicker: str, title: str, lede: str) -> None:
    """Kicker, display title and lede. In the sandbox the kicker carries a visible demo marker."""
    marker = f"  {DEMO_MARKER}" if state.using_demo() else ""
    st.caption(f"{kicker.upper()}{marker}")
    st.title(title)
    measure, _ = st.columns([2, 1])
    measure.markdown(lede)
    st.space("small")


def section(title: str, note: str = "") -> None:
    """A serif section heading with an optional one-line note."""
    st.subheader(title)
    if note:
        st.caption(note)


def theme_type() -> str:
    """'light' or 'dark', as reported by the browser. Light when unknown (Streamlit reports the
    mode only after the first run of a session)."""
    try:
        return "dark" if st.context.theme.type == "dark" else "light"
    except Exception:                       # outside a browser session (tests, scripts)
        return "light"


def decision_badge(decision: str, sub_type: str = "") -> str:
    """Markdown for a coloured decision badge, e.g. REPLACE · supersede."""
    colour = DECISION_COLOURS.get(decision, "gray")
    icon = DECISION_ICONS.get(decision)
    extra = f" · {sub_type.replace('_', ' ')}" if sub_type else ""
    prefix = f":material/{icon}: " if icon else ""
    return f":{colour}-badge[{prefix}{decision}{extra}]"


def status_pill(status: str) -> str:
    """Markdown for a memory status badge."""
    return f":{STATUS_COLOURS.get(status, 'gray')}-badge[{STATUS_LABELS.get(status, status)}]"


def stat_tile(label: str, value, help: str) -> None:
    st.metric(label, value, help=help)


def empty_state(title: str, body: str, icon: str = "inbox") -> None:
    with st.container(border=True):
        st.markdown(f"#### :material/{icon}: {title}")
        st.markdown(body)


def decision_item(d) -> None:
    """One decision, told as a sentence, with the formal label underneath.
    `d` is a decisions row joined with its observation (text, observed_at) and, when available,
    the memory's entity_name / attribute / scope / value."""
    keys = d.keys()
    when = (d["observed_at"] or d["created_at"] or "")[:10]
    date_col, body = st.columns([1, 5], gap="medium")
    date_col.markdown(f":gray[{when}]")
    with body:
        subject = ""
        if "entity_name" in keys and d["entity_name"]:
            subject = f"**{plain(d['entity_name'])} · {attribute_label(d['attribute'])}**"
            if d["scope"] and d["scope"] != "general":
                subject += f" *({plain(d['scope'])})*"
            subject += f" = **{plain(d['value'])}** "
        st.markdown(f"{subject}— {DECISION_PHRASES.get(d['decision'], d['decision'].lower())}.")
        if d["text"]:
            st.markdown(f":gray[*“{plain(d['text'])}”*]")
        st.caption(f"{decision_badge(d['decision'], d['sub_type'])}  M{d['memory_id']} · by {d['decided_by']} · "
                   f"{plain(d['explanation'])}")


def same_day(r) -> bool:
    """Replaced on the day it began. Periods are [valid_from, valid_to), so equal dates are an empty
    period: the value is kept as history but was the value on no whole day."""
    return bool(r["valid_from"]) and r["valid_to"] == r["valid_from"]


def valid_period(r) -> str:
    """'2026-06-01 (approx.) → now' from a memories row; '2026-12-03 (replaced the same day)' when
    the value ended on the day it began."""
    start = (r["valid_from"] + (" (approx.)" if r["valid_from_approx"] else "")) if r["valid_from"] else "unknown"
    if same_day(r):
        return f"{start} (replaced the same day)"
    return f"{start} → {r['valid_to'] or 'now'}"


EXTRACTION_LABELS = {"llm": "AI extraction (Gemini), checked by MemoryMesh's rules",
                     "rules": "Rule-based extraction (no AI)", "demo": "Saved demo claims, checked by the rules"}


def evidence_panel(conn, memory_id: int) -> None:
    """Everything stored about where one memory came from and what happened to it."""
    from memorymesh.evidence import evidence_for

    ev = evidence_for(conn, memory_id)
    if ev is None:
        st.caption(f"M{memory_id} does not exist.")
        return
    m = ev.memory
    with st.container(border=True):
        st.caption(f"EVIDENCE · M{m['id']}")
        st.markdown(f"### {plain(m['entity_name'])} · {attribute_label(m['attribute'])} · *{plain(m['scope'])}* = "
                    f"{plain(m['value'])}")
        st.markdown(f"**Status:** {status_pill(m['status'])}  ·  **Valid:** {valid_period(m)}  ·  "
                    f"**Learned:** {m['recorded_at']}")
        st.markdown(f"**Original text:** {plain(m['observation_text'])}")
        when, where = st.columns(2, gap="large")
        with when:
            st.markdown("##### When")
            st.markdown(f"- True from **{m['valid_from'] or 'unknown'}**"
                        + (" (estimated: no date was written, the date received was used)"
                           if m["valid_from"] and m["valid_from_approx"] else "")
                        + (" — **replaced the same day**\n" if same_day(m)
                           else f" to **{m['valid_to'] or 'now'}**\n")
                        + f"- Received by MemoryMesh: {ev.received_at or 'unknown'}\n"
                        f"- Recorded in memory: {m['recorded_at']}\n"
                        f"- Stopped being believed: {m['superseded_at'] or 'still believed'}")
        with where:
            st.markdown("##### Where from")
            st.markdown(f"- First source: **{plain(m['source_name'])}** (trust: {m['source_trust']})\n"
                        f"- Extraction: {EXTRACTION_LABELS.get(ev.extraction_method, ev.extraction_method or 'unknown')}\n"
                        f"- Supported by {len(ev.supporting)} observation(s) from "
                        f"{len({s['source_name'] for s in ev.supporting})} source(s)")
        with st.expander(f"Supporting evidence ({len(ev.supporting)})", icon=":material/source:"):
            for s in ev.supporting:
                st.markdown(f"- **{plain(s['source_name'])}** ({s['source_trust']}) · "
                            f"received {(s['observed_at'] or '')[:10]}"
                            f": *{plain(s['text'])}*")
        with st.expander(f"Decisions ({len(ev.decisions)})", icon=":material/gavel:"):
            for d in ev.decisions:
                role = "about this memory" if d["memory_id"] == m["id"] else f"compared with it (M{d['memory_id']})"
                st.markdown(f"- {decision_badge(d['decision'], d['sub_type'])} by {d['decided_by']}, {role}: "
                            f"{plain(d['explanation'])}")
        with st.expander(f"Change history ({len(ev.history)})", icon=":material/history:"):
            st.dataframe(pd.DataFrame(ev.history), hide_index=True, alt=f"Change history of memory M{m['id']}")


def memories_frame(rows) -> pd.DataFrame:
    return pd.DataFrame([{
        "ID": f"M{r['id']}", "Status": STATUS_LABELS.get(r["status"], r["status"]),
        "Entity": r["entity_name"], "Attribute": attribute_label(r["attribute"]), "Scope": r["scope"],
        "Value": r["value"],
        "Valid from": (r["valid_from"] + (" ~" if r["valid_from_approx"] else "")) if r["valid_from"] else "unknown",
        "Valid to": r["valid_to"] or "", "Source": r["source_name"], "Sources": r["evidence_count"],
        "Recorded": (r["recorded_at"] or "")[:10],
    } for r in rows])
