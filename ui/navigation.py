"""The pages of each workspace: one list per workspace, used by app.py to build the navigation and by
shared pages to link only to pages that exist in the workspace being shown.

The first page of each workspace is its home: after a workspace switch the app opens it, so a page from
the other workspace is never left on screen.
"""
from collections import namedtuple

import streamlit as st

from . import state

Spec = namedtuple("Spec", "path title icon help")

PAGES = {
    state.STANDARD: {
        "": [
            Spec("app_pages/overview.py", "Home", "home",
                 "Your memory at a glance: what changed recently and what is waiting for you."),
        ],
        "Remember": [
            Spec("app_pages/capture.py", "Add something to remember", "edit_note",
                 "Write it down. MemoryMesh shows what it would change before anything is saved."),
            Spec("app_pages/library.py", "Your archive", "local_library",
                 "Every memory, current and past, with where it came from (formerly the Memory library)."),
            Spec("app_pages/timeline.py", "How things changed", "timeline",
                 "One subject's history: each value, when it was true, and why it changed."),
            Spec("app_pages/graph.py", "Connections", "hub",
                 "What MemoryMesh knows about each subject, and which value replaced which."),
        ],
        "Understand": [
            Spec("app_pages/intelligence.py", "Things to review", "rate_review",
                 "Conflicts MemoryMesh will not guess about (the Intelligence centre)."),
            Spec("app_pages/impact.py", "See what will change", "compare_arrows",
                 "The detailed impact preview: every consequence, field by field, before saving."),
            Spec("app_pages/ask.py", "Ask about what you remember", "forum",
                 "Plain-English questions, answered only from memory, with the evidence."),
        ],
        "Settings": [
            Spec("app_pages/settings.py", "Settings & privacy", "shield_lock",
                 "Where your data lives, what leaves this computer, and how it looks."),
        ],
    },
    state.DEPENDENCY: {
        "": [
            Spec("app_pages/dependency_overview.py", "Dependency overview", "account_tree",
                 "What this workspace is for, and where to start."),
        ],
        "Dependencies": [
            Spec("app_pages/capture.py", "Add or link subjects", "add_link",
                 "Record a fact, or that one subject depends on another. Previewed before anything is saved."),
            Spec("app_pages/graph.py", "Dependency graph", "hub",
                 "Subjects, their values, and the 'depends on' links between them, with revalidation marks."),
            Spec("app_pages/dependencies.py", "Manage dependencies", "cable",
                 "Every dependency link with its state and problems. Edit or remove a link, previewed first; "
                 "nothing is deleted."),
        ],
        "Understand": [
            Spec("app_pages/revalidation.py", "Impact & revalidation", "published_with_changes",
                 "Which memories may be out of date because something they depend on changed, why, and which "
                 "were confirmed again since."),
            Spec("app_pages/intelligence.py", "Things to review", "rate_review",
                 "Conflicts in this workspace that MemoryMesh will not guess about."),
            Spec("app_pages/ask.py", "Ask about dependencies", "forum",
                 "Plain-English questions about this workspace, with how well each answer is supported."),
        ],
        "Settings": [
            Spec("app_pages/settings.py", "Settings & privacy", "shield_lock",
                 "Where this workspace's data lives, and what leaves this computer."),
        ],
    },
}


def specs(workspace: str) -> dict:
    return PAGES[workspace]


def paths(workspace: str) -> list:
    return [spec.path for section in PAGES[workspace].values() for spec in section]


def home_path(workspace: str) -> str:
    return paths(workspace)[0]


def available(path: str) -> bool:
    """True if the page is part of the workspace being shown (a link to any other page would fail)."""
    return path in paths(state.current_workspace())


def build(workspace: str) -> dict:
    """{section: [st.Page]} for st.navigation. The first page is the workspace's default (home)."""
    return {section: [st.Page(spec.path, title=spec.title, icon=f":material/{spec.icon}:", help=spec.help,
                              default=(spec.path == home_path(workspace)))
                      for spec in section_specs]
            for section, section_specs in PAGES[workspace].items()}
