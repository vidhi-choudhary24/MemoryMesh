"""Design tokens and product language shared by every page.

Colours live in .streamlit/config.toml (one palette per Light / Dark mode). Pages refer to them only
through Streamlit's named colours (":green-badge[...]"), so every badge follows the mode the reader
chose. This module maps MemoryMesh concepts onto those names, and holds the plain-language wording
used in the main interface; the formal decision labels stay visible in detailed views.

The brand assets (logo, icon, illustrations) are SVG files in assets/branding/; BRAND names them.
"""
from pathlib import Path

TAGLINE = "Memory that understands change."
POSITIONING = "An intelligent memory operating system"
LOCKUP_TAGLINE = "Conflict-aware AI memory"

# ---- Brand assets (assets/branding/). Logos come in a dark-page and a light-page version. ----
_BRANDING = Path(__file__).resolve().parent.parent / "assets" / "branding"
BRAND = {
    "header": {"dark": _BRANDING / "logos" / "memorymesh-logo-header-dark.svg",
               "light": _BRANDING / "logos" / "memorymesh-logo-header-light.svg"},
    "lockup": {"dark": _BRANDING / "logos" / "memorymesh-logo-dark.svg",
               "light": _BRANDING / "logos" / "memorymesh-logo-light.svg"},
    "symbol": {"dark": _BRANDING / "logos" / "memorymesh-symbol.svg",
               "light": _BRANDING / "logos" / "memorymesh-symbol-light.svg"},
    "favicon": _BRANDING / "icons" / "favicon-64.png",
}
# Text-free illustrations; each reads on both the dark and the light page
ILLUSTRATIONS = {name: _BRANDING / "illustrations" / f"{name}.svg"
                 for name in ("conflict-resolution", "dependency-graph", "memory-timeline", "revalidation",
                              "ask-retrieval")}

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

# ---- Support labels (memorymesh.confidence): words with a colour, never a number ----
SUPPORT_COLOURS = {"well_supported": "green", "supported": "blue", "needs_attention": "orange"}
SUPPORT_ICONS = {"well_supported": "verified", "supported": "check_circle", "needs_attention": "priority_high"}

# ---- Graph colours (Graphviz draws outside Streamlit's theme, so it gets one palette per mode;
#      the values match .streamlit/config.toml) ----
GRAPH_PALETTES = {
    # dependency: DEPENDS_ON edges, in the theme's named blue (no other graph edge uses it)
    "light": {"dependency": "#1D4ED8",
              "text": "#0B1026", "muted": "#475569", "edge": "#94A3B8", "entity_fill": "#DDE6FB",
              "entity_line": "#2563EB", "memory_fill": "#F8FAFC",
              "status": {"active": "#047857", "historical": "#475569", "corrected": "#475569",
                         "pending_review": "#C2410C", "rejected": "#B91C1C"}},
    "dark": {"dependency": "#60A5FA",
             "text": "#E2E8F0", "muted": "#94A3B8", "edge": "#475569", "entity_fill": "#1B2550",
             "entity_line": "#06E5FF", "memory_fill": "#050816",
             "status": {"active": "#34D399", "historical": "#94A3B8", "corrected": "#94A3B8",
                        "pending_review": "#FB923C", "rejected": "#F87171"}},
}
