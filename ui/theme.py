"""Design tokens and product language shared by every page.

Colours live in .streamlit/config.toml (one palette per Light / Dark mode). Pages refer to them only
through Streamlit's named colours (":green-badge[...]"), so every badge follows the mode the reader
chose. This module maps MemoryMesh concepts onto those names, and holds the plain-language wording
used in the main interface; the formal decision labels stay visible in detailed views.
"""

TAGLINE = "Memory that understands change."
POSITIONING = "An intelligent memory operating system"

# ---- Formal decision vocabulary (kept in badges, evidence and technical details) ----
DECISION_COLOURS = {"REPLACE": "blue", "MODIFY": "violet", "COEXIST": "green", "REJECT": "red", "REVIEW": "orange"}
DECISION_ICONS = {"REPLACE": "swap_horiz", "MODIFY": "edit_note", "COEXIST": "call_split",
                  "REJECT": "block", "REVIEW": "rate_review"}
DECISION_ORDER = ["REPLACE", "MODIFY", "COEXIST", "REJECT", "REVIEW"]   # = chartCategoricalColors order

# ---- Plain language for the same decisions ----
DECISION_PHRASES = {
    "REPLACE": "replaced an older value",
    "MODIFY": "corrected what was known",
    "COEXIST": "added alongside what was known",
    "REJECT": "was set aside",
    "REVIEW": "was held for your review",
}
DECISION_PREVIEW_PHRASES = {
    "REPLACE": "This would replace what MemoryMesh believes now. The old value is kept as history.",
    "MODIFY": "This would correct what MemoryMesh knows. The earlier version is kept, marked as corrected.",
    "COEXIST": "This would be added alongside what is already known. Nothing existing changes.",
    "REJECT": "This would be set aside: it conflicts with something more trustworthy. It is still recorded.",
    "REVIEW": "This conflicts with what is known, and MemoryMesh will not guess. It would wait for your decision.",
}

STATUS_COLOURS = {"active": "green", "historical": "gray", "corrected": "gray",
                  "pending_review": "orange", "rejected": "red"}
STATUS_LABELS = {"active": "Active", "historical": "Historical", "corrected": "Corrected",
                 "pending_review": "Pending review", "rejected": "Rejected"}

# ---- Graph colours (Graphviz draws outside Streamlit's theme, so it gets one palette per mode;
#      the values match .streamlit/config.toml) ----
GRAPH_PALETTES = {
    "light": {"text": "#1E1C18", "muted": "#6B655A", "edge": "#8C8577", "entity_fill": "#E4E8D4",
              "entity_line": "#55602F", "memory_fill": "#FAF7F0",
              "status": {"active": "#4D7340", "historical": "#6B655A", "corrected": "#6B655A",
                         "pending_review": "#B0502A", "rejected": "#A23B2C"}},
    "dark": {"text": "#EFEAE0", "muted": "#A8A194", "edge": "#8A8478", "entity_fill": "#2E3324",
             "entity_line": "#9CBB86", "memory_fill": "#1B1A17",
             "status": {"active": "#9CBB86", "historical": "#A8A194", "corrected": "#A8A194",
                        "pending_review": "#E0956A", "rejected": "#E58C78"}},
}
