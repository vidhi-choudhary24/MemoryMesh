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
    # focus / focus_fill: the node chosen under Inspect and its arrows (brand cyan, darkened in light mode)
    "light": {"dependency": "#1D4ED8",
              "text": "#0B1026", "muted": "#475569", "edge": "#94A3B8", "entity_fill": "#DDE6FB",
              "entity_line": "#2563EB", "memory_fill": "#F8FAFC",
              "focus": "#0E7490", "focus_fill": "#DDF4F8",
              "status": {"active": "#047857", "historical": "#475569", "corrected": "#475569",
                         "pending_review": "#C2410C", "rejected": "#B91C1C"}},
    "dark": {"dependency": "#60A5FA",
             "text": "#E2E8F0", "muted": "#94A3B8", "edge": "#475569", "entity_fill": "#1B2550",
             "entity_line": "#06E5FF", "memory_fill": "#050816",
             "focus": "#06E5FF", "focus_fill": "#0B2238",
             "status": {"active": "#34D399", "historical": "#94A3B8", "corrected": "#94A3B8",
                        "pending_review": "#FB923C", "rejected": "#F87171"}},
}

# ---- Interface layer (ui/memorymesh.css): glass surfaces, ambient light, hover / focus / press feedback ----
# The stylesheet uses only these variables, so it follows the mode the reader chose. Surfaces are
# translucent versions of the theme's own panel colours over the theme's page colour, so text keeps the
# contrast that tests/test_theme.py checks (it also checks the blended surface colours).
STYLE_TOKENS = {
    "light": {
        "accent": "#0E7490", "accent-2": "#7C3AED", "focus": "#2563EB",
        "surface": "rgba(255, 255, 255, 0.72)", "surface-solid": "#FFFFFF",
        "surface-strong": "rgba(255, 255, 255, 0.88)",
        "border": "rgba(37, 99, 235, 0.16)", "border-hover": "rgba(37, 99, 235, 0.42)",
        "edge-light": "rgba(37, 99, 235, 0.35)",
        "glow": "rgba(37, 99, 235, 0.14)", "glow-strong": "rgba(14, 116, 144, 0.45)",
        "shadow": "0 1px 2px rgba(15, 23, 42, 0.05), 0 10px 28px -18px rgba(30, 58, 138, 0.35)",
        "ambient-1": "rgba(6, 182, 212, 0.10)", "ambient-2": "rgba(124, 58, 237, 0.07)",
        "nav-hover": "rgba(37, 99, 235, 0.08)", "nav-active": "rgba(37, 99, 235, 0.14)",
        "primary-a": "#2563EB", "primary-b": "#6D28D9", "on-primary": "#FFFFFF", "primary-glow": "rgba(37, 99, 235, 0.35)",
    },
    "dark": {
        "accent": "#06E5FF", "accent-2": "#A855F7", "focus": "#06E5FF",
        "surface": "rgba(14, 21, 48, 0.62)", "surface-solid": "#0E1530",
        "surface-strong": "rgba(14, 21, 48, 0.86)",
        "border": "rgba(96, 165, 250, 0.16)", "border-hover": "rgba(6, 229, 255, 0.45)",
        "edge-light": "rgba(6, 229, 255, 0.40)",
        "glow": "rgba(6, 229, 255, 0.14)", "glow-strong": "rgba(6, 229, 255, 0.55)",
        "shadow": "inset 0 1px 0 rgba(255, 255, 255, 0.04), 0 12px 32px -18px rgba(0, 0, 0, 0.75)",
        "ambient-1": "rgba(6, 229, 255, 0.07)", "ambient-2": "rgba(168, 85, 247, 0.09)",
        "nav-hover": "rgba(6, 229, 255, 0.07)", "nav-active": "rgba(6, 229, 255, 0.13)",
        "primary-a": "#2563EB", "primary-b": "#6D28D9", "on-primary": "#FFFFFF", "primary-glow": "rgba(59, 130, 246, 0.45)",
    },
}
STYLESHEET = Path(__file__).resolve().parent / "memorymesh.css"


def style_sheet(mode: str) -> str:
    """The interface layer for one mode: the MemoryMesh variables, then ui/memorymesh.css."""
    tokens = STYLE_TOKENS.get(mode, STYLE_TOKENS["light"])
    variables = "".join(f"--mm-{name}:{value};" for name, value in tokens.items())
    return f"<style>:root{{{variables}}}\n{STYLESHEET.read_text(encoding='utf-8')}</style>"


def apply_styles(mode: str) -> None:
    """Load the interface layer once per run. CSS only: no markup and no script reach the page."""
    import streamlit as st
    st.html(style_sheet(mode))
