"""Stage 4C: the Impact & revalidation page (AppTest, temporary files). Read-only, Dependency workspace only.

Three temporary databases; My memory and the Demo sandbox hold their own subjects (Server Mine, Server
Sandbox) so any leak into this page would show. Rules extraction only; no network; data/ is never opened.
"""
import hashlib
import sqlite3

import pytest
import streamlit as st
from streamlit.testing.v1 import AppTest

from memorymesh import config, db, dependency_scenario as scenario
from memorymesh.memory import ingest
from ui import state
from ui import it_changed
from ui import review_later
from ui import still_true

APP = config.ROOT / "app.py"
PAGE = "app_pages/revalidation.py"


def note(conn, text, date, source="Ops Wiki", trust="verified"):
    report = ingest(conn, text, source, trust, date, mode="rules")
    assert report.error is None and report.outcomes, (text, report.error)


def depend(conn, entity, upstream, date="2026-01-05"):
    ingest(conn, f"{entity} depends on {upstream}.", "Ops Wiki", "verified", date, mode="demo",
           demo_claims=[{"entity": entity, "attribute": "depends_on_python_version", "value": upstream, "scope": None}])


def fingerprint(path) -> str:
    st.cache_resource.clear()
    return hashlib.sha256(open(path, "rb").read()).hexdigest()


@pytest.fixture
def paths(tmp_path, monkeypatch):
    paths = {name: tmp_path / f"{name}.db" for name in ("mine", "sandbox", "workspace")}
    monkeypatch.setattr(config, "DB_PATH", paths["mine"])
    monkeypatch.setattr(config, "DEMO_DB_PATH", paths["sandbox"])
    monkeypatch.setattr(config, "DEPENDENCY_DB_PATH", paths["workspace"])
    monkeypatch.setattr(config, "EXTRACTION_MODE", "rules")
    for name, subject in (("mine", "Server Mine"), ("sandbox", "Server Sandbox")):
        c = db.connect(paths[name])
        note(c, f"{subject} uses Python 3.9 in production.", "2026-01-05")
        c.close()
    db.connect(paths["workspace"]).close()
    st.cache_resource.clear()
    yield paths
    st.cache_resource.clear()


def fill(path, steps) -> None:
    c = db.connect(path)
    try:
        steps(c)
    finally:
        c.close()
    st.cache_resource.clear()


def acts(upto):
    def run(conn):
        check = scenario.Checks(lambda line: None)
        for act in (scenario.act1, scenario.act2, scenario.act3)[:upto]:
            act(conn, check)
        assert upto == 0 or check.ok                # Checks.ok is False when nothing was checked
    return run


def open_page() -> AppTest:
    at = AppTest.from_file(str(APP), default_timeout=60).run()
    at.sidebar.radio(key=state.WORKSPACE_KEY).set_value(state.DEPENDENCY).run()
    at.switch_page(PAGE).run()
    assert not at.exception, at.exception
    assert at.title[0].value == "Impact & *revalidation*"
    return at


def flagged(at) -> list:
    """The memory ids of the 'Needs revalidation' cards, read from the page."""
    import re
    return sorted({int(m) for m in re.findall(r"· M(\d+) · last confirmed", text(at))})


def metrics(at) -> dict:
    return {m.label: m.value for m in at.metric}


def text(at) -> str:
    return " ".join([m.value for m in at.markdown] + [c.value for c in at.caption] +
                    [e.label for e in at.expander])


def test_empty_workspace(paths):
    at = open_page()
    assert metrics(at) == {} and "This workspace is empty" in text(at)


def test_memories_but_no_links(paths):
    fill(paths["workspace"], lambda c: note(c, "App Nimbus uses Python 3.11 in production.", "2026-01-05"))
    at = open_page()
    assert metrics(at) == {} and "No dependency links yet" in text(at)


def test_act1_links_but_no_change(paths):
    fill(paths["workspace"], acts(1))
    at = open_page()
    assert metrics(at) == {} and "No watched value has changed yet" in text(at) and "3 dependency links" in text(at)


def test_act2_two_memories_need_revalidation(paths):
    fill(paths["workspace"], acts(2))
    before = fingerprint(paths["workspace"])
    at = open_page()
    assert metrics(at) == {"Need revalidation": "2", "Changes responsible": "1", "Impact paths": "2",
                           "Already revalidated": "0"}
    shown = text(at)
    assert "#### App Nimbus" in shown and "#### App Ledger" in shown
    assert "**Path:** Server Orion → App Nimbus → App Ledger · 2 hops (dependency links M5, M6)" in shown
    assert "**Path:** Server Orion → App Nimbus · 1 hop (dependency link M5)" in shown
    assert "is App Ledger's Python version (production) still **3.11**?" in shown
    assert "last confirmed 2026-01-06 09:00" in shown and "Revalidation:" in shown
    assert "FLAGS MEMORIES NOW" in shown and "Flags M2, M3." in shown
    assert "No memory has been confirmed again" in shown
    # Stage 4D-2: "Still true" on M2 and M3; Stage 4D-3: "It changed" beside each, and "Report a change";
    # Stage 4D-4: "Review later" beside those. Showing the page writes nothing.
    assert [b.key for b in at.button] == [still_true.key(2, "open"), it_changed.key("card", 2, "open"),
                                          review_later.key(2, "open"),
                                          still_true.key(3, "open"), it_changed.key("card", 3, "open"),
                                          review_later.key(3, "open"),
                                          it_changed.PREFIX + "picker_open"]
    assert fingerprint(paths["workspace"]) == before


def test_act3_one_memory_with_two_reasons_and_a_fact_recorded_after(paths):
    fill(paths["workspace"], acts(3))
    at = open_page()
    assert metrics(at) == {"Need revalidation": "1", "Changes responsible": "2", "Impact paths": "2",
                           "Already revalidated": "0"}
    shown = text(at)
    assert "REASON 1 OF 2" in shown and "REASON 2 OF 2" in shown and shown.count("#### ") == 1
    assert "RECORDED AFTER THE CHANGE" in shown and "M9: recorded on 2026-03-05" in shown


def test_a_revalidated_memory_is_listed_with_its_confirmation(paths):
    def steps(c):
        acts(2)(c)
        note(c, "App Ledger uses Python 3.11 in production.", "2026-03-10", "Me", "normal")
    fill(paths["workspace"], steps)
    at = open_page()
    assert metrics(at) == {"Need revalidation": "1", "Changes responsible": "1", "Impact paths": "1",
                           "Already revalidated": "1"}
    shown = text(at)
    assert "#### App Ledger" not in shown and "#### App Nimbus" in shown
    assert "MemoryMesh detected the upstream change, and this memory was subsequently confirmed." in shown
    assert "Confirmed again by **Me** (normal) on 2026-03-10" in shown


def test_all_reached_memories_revalidated_puts_the_change_in_its_own_group(paths):
    def steps(c):
        acts(2)(c)
        note(c, "App Ledger uses Python 3.11 in production.", "2026-03-10", "Me", "normal")
        note(c, "App Nimbus uses Python 3.11 in production.", "2026-03-10", "Me", "normal")
    fill(paths["workspace"], steps)
    at = open_page()
    assert metrics(at)["Need revalidation"] == "0" and metrics(at)["Already revalidated"] == "2"
    shown = text(at)
    assert "REACHED MEMORIES, ALL CONFIRMED AGAIN SINCE" in shown and "FLAGS MEMORIES NOW" not in shown
    assert "Nothing needs revalidation now." in shown


def test_watched_without_impact_and_unwatched_changes_are_kept_apart(paths):
    def steps(c):
        acts(2)(c)
        note(c, "Server Vega uses Python 3.10 in production.", "2026-01-04")
        depend(c, "App Empty", "Server Vega")                                # App Empty has no facts
        note(c, "On 2026-03-03, Server Vega migrated to Python 3.12 in production.", "2026-03-04", "SRE Lead", "normal")
        note(c, "Server Zephyr uses Python 3.10 in production.", "2026-01-04")
        note(c, "On 2026-03-05, Server Zephyr migrated to Python 3.13 in production.", "2026-03-06", "SRE Lead", "normal")
    fill(paths["workspace"], steps)
    at = open_page()
    shown = text(at)
    assert "WATCHED, BUT NOTHING IT COULD FLAG" in shown and "Watched by **App Empty**." in shown
    assert "Changes no dependency link watches (1)" in shown and "Server Zephyr" in shown
    assert metrics(at)["Changes responsible"] == "1"


def test_links_go_to_pages_of_this_workspace(paths):
    fill(paths["workspace"], acts(2))
    at = open_page()
    found = {link.proto.label: link.proto.page for link in at.get("page_link")}
    # The overview is the workspace's home page, whose URL path is empty
    assert found == {"Dependency overview": "", "Dependency graph": "graph", "Add or link subjects": "capture",
                     "Ask about dependencies": "ask"}


@pytest.mark.parametrize("upto", [0, 1, 2, 3])
def test_the_page_writes_nothing_and_shows_only_this_workspace(paths, upto):
    fill(paths["workspace"], acts(upto))
    before = {name: fingerprint(path) for name, path in paths.items()}
    at = open_page()
    at.run()
    # Stage 4D-2: "Still true" on the flagged memories' cards; Stage 4D-3: "It changed" beside each, and
    # "Report a change" whenever this workspace has current values; Stage 4D-4: "Review later" beside each.
    # Showing the page saves nothing
    assert not at.exception
    c = sqlite3.connect(str(paths["workspace"]))
    has_values = c.execute("SELECT COUNT(*) FROM memories WHERE status = 'active'").fetchone()[0] > 0
    c.close()
    expected = ([still_true.key(m, "open") for m in flagged(at)] + [it_changed.key("card", m, "open") for m in flagged(at)]
                + [review_later.key(m, "open") for m in flagged(at)]
                + ([it_changed.PREFIX + "picker_open"] if has_values else []))
    assert sorted(b.key for b in at.button) == sorted(expected)
    assert "Dependency workspace]" in at.main.caption[0].value                   # the workspace badge
    assert "Server Mine" not in text(at) and "Server Sandbox" not in text(at)
    assert {name: fingerprint(path) for name, path in paths.items()} == before


def test_standard_memory_does_not_have_the_page(paths):
    at = AppTest.from_file(str(APP), default_timeout=60).run()
    for store in (state.MY_MEMORY, state.DEMO_SANDBOX):
        at.sidebar.radio(key=state.STORE_KEY).set_value(store).run()
        with pytest.raises(ValueError, match="Could not find a navigation page"):
            at.switch_page(PAGE)


def test_the_page_source_writes_only_through_the_still_true_backend():
    """Stage 4D-2 replaced 'no button': the page and its one action never write directly. The only write is
    revalidation.commit_still_true(), run inside state.write_connection()."""
    page = (config.ROOT / PAGE).read_text(encoding="utf-8")
    action = (config.ROOT / "ui" / "still_true.py").read_text(encoding="utf-8")
    for source in (page, action):
        for word in ("INSERT", "UPDATE ", "DELETE", "ingest(", "preview.commit", "from memorymesh.preview",
                     "resolve_review", "load_dependency_scenario", "form_submit_button", ".execute(\"BEGIN"):
            assert word not in source, word
    assert "st.button" not in page and "commit" not in page
    assert action.count("rv.commit_still_true(") == 1
    assert "functools.partial(state.write_connection, store)" in action
