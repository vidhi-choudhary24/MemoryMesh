"""The editorial Light / Dark design system.

What is checked here:
  * both modes are defined completely, which is what turns on Streamlit's Light / Dark switch;
  * every text / surface pair in both modes is readable (WCAG contrast);
  * fonts are Streamlit's bundled faces, so the app looks the same offline;
  * charts, badges and the graph use the same colours, per mode;
  * no page or component hard-codes a colour, raw HTML or CSS (nothing is dark-only or light-only);
  * the plain-language navigation, and the theme-aware graph drawing;
  * the interface layer (ui/memorymesh.css): colours only from STYLE_TOKENS, stable selectors only, no
    script or remote resource, reduced motion respected, focus visible, and text readable on the blended
    glass surfaces in both modes.

Not checked here: the browser remembering the choice. Streamlit stores it in the browser's local
storage (per page address), which AppTest does not run; it was measured in a real browser instead
(see the Phase 1.5 report).
"""
import re
import tomllib

import pytest

from memorymesh import config
from ui.theme import DECISION_COLOURS, DECISION_ORDER, GRAPH_PALETTES, STATUS_COLOURS

THEME = tomllib.loads((config.ROOT / ".streamlit" / "config.toml").read_text(encoding="utf-8"))["theme"]
MODES = ("light", "dark")
NAMED = ("blue", "violet", "green", "red", "orange", "yellow", "gray")


def luminance(hex_colour: str) -> float:
    channels = [int(hex_colour.lstrip("#")[i:i + 2], 16) / 255 for i in (0, 2, 4)]
    linear = [c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4 for c in channels]
    return 0.2126 * linear[0] + 0.7152 * linear[1] + 0.0722 * linear[2]


def contrast(a: str, b: str) -> float:
    hi, lo = sorted((luminance(a), luminance(b)), reverse=True)
    return (hi + 0.05) / (lo + 0.05)


def test_both_modes_are_complete_and_define_the_same_keys():
    assert set(MODES) <= set(THEME)                    # both sections exist: the Light / Dark switch is on
    assert set(THEME["light"]) == set(THEME["dark"])
    assert set(THEME["light"]["sidebar"]) == set(THEME["dark"]["sidebar"])
    for mode in MODES:
        for key in ("backgroundColor", "secondaryBackgroundColor", "textColor", "primaryColor", "linkColor",
                    "borderColor", "chartCategoricalColors", *(f"{n}Color" for n in NAMED)):
            assert key in THEME[mode], (mode, key)
    assert not any(key.endswith("Color") for key in THEME)   # no colour on [theme] leaking into one mode


@pytest.mark.parametrize("mode", MODES)
def test_every_text_and_surface_pair_is_readable(mode):
    t, side = THEME[mode], THEME[mode]["sidebar"]
    for surface in (t["backgroundColor"], t["secondaryBackgroundColor"]):
        assert contrast(t["textColor"], surface) >= 7                    # body text: WCAG AAA
        assert contrast(t["linkColor"], surface) >= 4.5
        for name in NAMED:                                                 # badges, coloured text, status
            assert contrast(t[f"{name}Color"], surface) >= 4.4, (mode, name)
    assert contrast(t["primaryColor"], "#FFFFFF") >= 4.5                 # label on a primary button
    assert contrast(t["primaryColor"], t["backgroundColor"]) >= 3        # the button itself is visible
    for surface in (side["backgroundColor"], side["secondaryBackgroundColor"]):
        assert contrast(side["textColor"], surface) >= 7
        assert contrast(side["linkColor"], surface) >= 4.5
    assert contrast(t["dataframeHeaderTextColor"], t["dataframeHeaderBackgroundColor"]) >= 4.5


def test_fonts_are_bundled_so_the_app_works_offline():
    assert THEME["font"] == "sans-serif" and THEME["headingFont"] == "sans-serif" and THEME["codeFont"] == "monospace"
    raw = (config.ROOT / ".streamlit" / "config.toml").read_text(encoding="utf-8")
    assert "http://" not in raw and "https://" not in raw and "fontFaces" not in raw


@pytest.mark.parametrize("mode", MODES)
def test_charts_badges_and_graph_share_one_palette(mode):
    t = THEME[mode]
    # chart colour i is the badge colour of decision i, so a chart legend matches the badges
    assert t["chartCategoricalColors"][:len(DECISION_ORDER)] == [t[f"{DECISION_COLOURS[d]}Color"]
                                                                 for d in DECISION_ORDER]
    assert set(DECISION_ORDER) == set(DECISION_COLOURS)
    palette = GRAPH_PALETTES[mode]
    for status, colour in palette["status"].items():
        assert colour == t[f"{STATUS_COLOURS[status]}Color"], (mode, status)
    assert palette["text"] == t["textColor"] and palette["memory_fill"] == t["backgroundColor"]
    assert contrast(palette["text"], palette["entity_fill"]) >= 7
    assert contrast(palette["muted"], t["backgroundColor"]) >= 4.5      # edge labels on the page


def test_no_page_hard_codes_colours_html_or_css():
    files = [config.ROOT / "app.py", *(config.ROOT / "app_pages").glob("*.py"), *(config.ROOT / "ui").glob("*.py")]
    for path in files:
        if path.name == "theme.py":
            continue
        source = path.read_text(encoding="utf-8")
        assert not re.search(r"#[0-9A-Fa-f]{6}\b", source), path.name
        for forbidden in ("unsafe_allow_html", "st.html", "<style", "components.v1"):
            assert forbidden not in source, (path.name, forbidden)


def test_navigation_uses_plain_language():
    # The page lists live in ui/navigation.py, one per workspace; app.py builds the navigation from them
    from ui import state
    from ui.navigation import PAGES

    def titles_of(workspace):
        return {spec.path: spec.title for section in PAGES[workspace].values() for spec in section}
    assert titles_of(state.DEPENDENCY) == {
        "app_pages/dependency_overview.py": "Dependency overview",
        "app_pages/capture.py": "Add or link subjects",
        "app_pages/graph.py": "Dependency graph",
        "app_pages/dependencies.py": "Manage dependencies",
        "app_pages/revalidation.py": "Impact & revalidation",
        "app_pages/intelligence.py": "Things to review",
        "app_pages/ask.py": "Ask about dependencies",
        "app_pages/settings.py": "Settings & privacy",
    }
    titles = titles_of(state.STANDARD)
    assert titles == {
        "app_pages/overview.py": "Home",
        "app_pages/capture.py": "Add something to remember",
        "app_pages/library.py": "Your archive",
        "app_pages/timeline.py": "How things changed",
        "app_pages/graph.py": "Connections",
        "app_pages/intelligence.py": "Things to review",
        "app_pages/impact.py": "See what will change",
        "app_pages/ask.py": "Ask about what you remember",
        "app_pages/settings.py": "Settings & privacy",
    }


@pytest.mark.parametrize("mode", MODES)
def test_graph_is_drawn_in_the_chosen_mode(mode):
    import networkx as nx

    from ui.graph_view import to_dot

    g = nx.DiGraph()
    g.add_node("E1", label="Server A", kind="entity")
    g.add_node("M1", label="M1: 3.12\nproduction\n[active]", kind="memory", status="active")
    g.add_node("M2", label="M2: 3.11\nproduction\n[historical]", kind="memory", status="historical")
    g.add_edge("E1", "M1", label="Python version")
    g.add_edge("M1", "M2", label="replaced", style="dashed")
    dot, palette = to_dot(g, mode), GRAPH_PALETTES[mode]
    assert 'bgcolor="transparent"' in dot and f'fontcolor="{palette["text"]}"' in dot
    assert f'color="{palette["status"]["active"]}"' in dot and f'color="{palette["status"]["historical"]}"' in dot
    assert "M1: 3.12\\nproduction\\nActive" in dot and "[active]" not in dot     # readable status, not a code
    assert 'label="  replaced  ", style=dashed' in dot
    other = "dark" if mode == "light" else "light"
    assert GRAPH_PALETTES[other]["text"] not in dot


# ---------------- the interface layer: ui/memorymesh.css with ui.theme.STYLE_TOKENS ----------------
from ui.theme import STYLE_TOKENS, STYLESHEET, style_sheet  # noqa: E402

CSS = STYLESHEET.read_text(encoding="utf-8")


def blend(rgba: str, base: str) -> str:
    """The solid colour a translucent rgba() surface shows over a solid page colour."""
    r, g, b, a = (float(x) for x in rgba[rgba.index("(") + 1:-1].split(","))
    under = [int(base.lstrip("#")[i:i + 2], 16) for i in (0, 2, 4)]
    return "#" + "".join(f"{round(c * a + u * (1 - a)):02X}" for c, u in zip((r, g, b), under))


def test_stylesheet_takes_colours_only_from_the_tokens():
    assert set(STYLE_TOKENS["light"]) == set(STYLE_TOKENS["dark"])
    assert not re.search(r"#[0-9A-Fa-f]{3,8}\b|rgba?\(|hsla?\(", CSS)        # every colour is a var(--mm-*)
    used = set(re.findall(r"var\(--mm-([a-z0-9-]+)\)", CSS))
    defined = set(STYLE_TOKENS["dark"]) | set(re.findall(r"--mm-([a-z0-9-]+):", CSS))
    assert used and used <= defined, used - defined


def test_stylesheet_is_css_only_with_stable_selectors():
    lowered = CSS.lower()
    for forbidden in ("<script", "javascript:", "@import", "url(", "http://", "https://", "expression(",
                      "st-emotion-cache", "transition: all", "transition:all"):
        assert forbidden not in lowered, forbidden
    assert not re.search(r"\.e[0-9a-z]{6,}\b", CSS)                         # no generated emotion classes
    assert "prefers-reduced-motion: reduce" in CSS and ":focus-visible" in CSS
    assert "(hover: hover) and (pointer: fine)" in CSS                       # hover effects only with a pointer
    for mode in MODES:
        sheet = style_sheet(mode)
        assert sheet.startswith("<style>") and sheet.endswith("</style>") and sheet.count("<") == 2
        assert f"--mm-accent:{STYLE_TOKENS[mode]['accent']};" in sheet


@pytest.mark.parametrize("mode", MODES)
def test_text_stays_readable_on_glass_surfaces(mode):
    t, s = THEME[mode], STYLE_TOKENS[mode]
    for surface in ("surface", "surface-strong", "nav-hover", "nav-active"):
        solid = blend(s[surface], t["backgroundColor"])
        assert contrast(t["textColor"], solid) >= 7, (mode, surface, solid)
        assert contrast(t["linkColor"], solid) >= 4.5, (mode, surface, solid)
    for end in ("primary-a", "primary-b"):                                   # white label on the gradient
        assert contrast(s["on-primary"], s[end]) >= 4.5, (mode, end)
    assert contrast(s["focus"], t["backgroundColor"]) >= 3                    # the focus ring is visible
    assert contrast(s["accent"], t["backgroundColor"]) >= 3                   # the active-page marker


@pytest.mark.parametrize("mode", MODES)
def test_graph_emphasises_the_chosen_node(mode):
    import networkx as nx

    from ui.graph_view import to_dot

    g = nx.DiGraph()
    g.add_node("E1", label="Server A", kind="entity")
    g.add_node("M1", label="M1: 3.12\nproduction\n[active]", kind="memory", status="active")
    g.add_node("M2", label="M2: 3.11\nproduction\n[historical]", kind="memory", status="historical")
    g.add_edge("E1", "M1", label="Python version")
    g.add_edge("M1", "M2", label="replaced", style="dashed")
    p = GRAPH_PALETTES[mode]
    plain, chosen = to_dot(g, mode), to_dot(g, mode, "M1")
    assert "peripheries" not in plain and "penwidth=2.2" not in plain and p["focus_fill"] not in plain
    m1 = next(line for line in chosen.splitlines() if line.startswith('  "M1" ['))
    assert "peripheries=2" in m1 and f'color="{p["status"]["active"]}"' in m1   # status colour kept
    assert m1.rindex(p["focus_fill"]) > m1.index(p["memory_fill"])                 # the tint wins
    arrows = [line for line in chosen.splitlines() if "->" in line]
    assert all(f'color="{p["focus"]}"' in line for line in arrows)                 # both arrows touch M1
    assert contrast(p["text"], p["focus_fill"]) >= 7
    assert contrast(p["focus"], THEME[mode]["backgroundColor"]) >= 4.5             # highlighted arrow labels
