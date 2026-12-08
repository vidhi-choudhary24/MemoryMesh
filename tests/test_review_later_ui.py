"""Stage 4D-4: "Review later" on the Impact & revalidation page (ui/review_later.py), driven through the real app with
AppTest. Temporary databases only; rules extraction; no network; data/ is never opened.

The Dependency workspace holds the guided scenario after Act 2 (M2 and M3 flagged by Server Orion's change from
3.11 [M1] to 3.12 [M8]). My memory and the Demo sandbox hold their own subjects.
"""
import hashlib
import sqlite3
from datetime import date, timedelta
from pathlib import Path

import pytest
import streamlit as st
from streamlit.testing.v1 import AppTest

from memorymesh import config, db, it_changed as ic, review_later as rl, schema
from ui import it_changed, review_later, state, still_true

from test_it_changed_ui import (APP, PAGE, PICKER_OPEN, WHY, body, card, dump, keys, make, metrics,  # noqa: F401
                                no_success, ok, open_page, paths, status, text)

GOOD = "I checked the current deployment configuration and this version is still in use."


def k(memory_id, name):
    return review_later.key(memory_id, name)


def sha(path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def rows(path) -> list:
    c = sqlite3.connect(str(path))
    c.row_factory = sqlite3.Row
    try:
        return [dict(r) for r in c.execute("SELECT * FROM review_deferrals ORDER BY id")]
    finally:
        c.close()


def others(path) -> str:
    """Everything in the database except review_deferrals."""
    c = sqlite3.connect(str(path))
    try:
        return "\n".join(line for line in c.iterdump() if "review_deferrals" not in line)
    finally:
        c.close()


def open_form(at, memory_id=2):
    at.button(key=k(memory_id, "open")).click().run()
    return ok(at)


def defer(at, memory_id=2, reason=None, after=None):
    if reason is not None:
        at.text_area(key=k(memory_id, "reason")).set_value(reason)
    if after is not None:
        at.date_input(key=k(memory_id, "after")).set_value(after)
    at.button(key=k(memory_id, "confirm")).click().run()
    return ok(at)


def deferred_card(memory_id) -> list:
    """A deferred card: "Review now" on its deferral line, then "Still true…" and "It changed…" (no "Review later…")."""
    return [k(memory_id, "reopen"), still_true.key(memory_id, "open"), it_changed.key(it_changed.CARD, memory_id, "open")]


def backend_change(path, memory_id, value):
    prepared = ic.prepare_it_changed(state.get_conn(str(path)), memory_id, value, "SRE Lead", WHY)
    assert ic.commit_it_changed(lambda: state.write_connection(state.DEPENDENCY_WORKSPACE), prepared).ok


# ---------------- the control ----------------

def test_every_flagged_card_offers_review_later_and_showing_the_page_writes_nothing(paths):
    before = {n: sha(p) for n, p in paths.items()}
    at = open_page()
    assert keys(at) == card(2) + card(3) + [PICKER_OPEN]
    assert [b.label for b in at.button if b.key == k(2, "open")] == ["Review later…"]
    assert {n: sha(p) for n, p in paths.items()} == before


def test_the_form_has_an_optional_reason_and_date_and_cancel_saves_nothing(paths):
    before = sha(paths["workspace"])
    at = open_form(open_page())
    assert at.text_area(key=k(2, "reason")).value in ("", None)
    assert at.date_input(key=k(2, "after")).value is None
    assert k(2, "open") not in keys(at) and still_true.key(2, "open") not in keys(at)    # one form per memory
    assert card(3) == [b for b in keys(at) if b in card(3)]
    assert "stays flagged and keeps counting as needing revalidation" in text(at)
    at.button(key=k(2, "cancel")).click().run()
    assert keys(ok(at)) == card(2) + card(3) + [PICKER_OPEN] and not at.text_area
    assert sha(paths["workspace"]) == before


# ---------------- deferring ----------------

def test_defer_review_saves_one_record_and_changes_nothing_else(paths):
    path = paths["workspace"]
    before, page_before = others(path), metrics(open_page())
    after = date.today() + timedelta(days=7)
    at = defer(open_form(open_page()), reason="Waiting for the platform team.", after=after)
    assert [s.proto.title for s in at.success] == ["Review later: M2"]
    assert "Waiting for the platform team." in body(at.success) and after.isoformat() in body(at.success)
    [row] = rows(path)
    assert (row["memory_id"], row["event"], row["reason"], row["review_after"]) == (
        2, "deferred", "Waiting for the platform team.", after.isoformat())
    assert others(path) == before                                      # memories, provenance, everything else
    assert metrics(at) == page_before                                   # still counted as needing revalidation
    assert keys(at) == [review_later.PREFIX + "dismiss"] + deferred_card(2) + card(3) + [PICKER_OPEN]
    assert "**Review later** · deferred on" in text(at) and f"review after {after.isoformat()}" in text(at)
    assert "It still needs revalidation; nothing about it was changed." in text(at)
    assert review_later.OPEN_KEY not in at.session_state and review_later.HELD_KEY not in at.session_state


def test_with_no_reason_and_no_date_it_is_saved_plainly(paths):
    at = defer(open_form(open_page()))
    assert at.success and "Reason" not in body(at.success)
    assert (rows(paths["workspace"])[0]["reason"], rows(paths["workspace"])[0]["review_after"]) == (None, None)
    assert "review after" not in text(at)


def test_a_due_review_after_date_is_marked_due(paths):
    at = defer(open_form(open_page()), after=date.today())
    assert f"review after {date.today().isoformat()} (due)" in text(at)


def test_a_refused_reason_is_shown_on_the_form_and_nothing_is_saved(paths):
    before = sha(paths["workspace"])
    at = defer(open_form(open_page()), reason="bell\x07")
    no_success(at)
    titles = [e.proto.title for e in at.error]
    assert titles == ["Reason not accepted: nothing was saved"] * 2, titles     # banner, and the form
    assert at.button(key=k(2, "confirm")) and sha(paths["workspace"]) == before


def test_flags_that_changed_while_the_form_was_open_are_refused(paths):
    path = paths["workspace"]
    at = open_form(open_page())
    backend_change(path, 8, "3.13")                                     # another reason appears meanwhile
    before = sha(path)
    at = defer(at)
    no_success(at)
    assert [e.proto.title for e in at.error][0] == "The flags changed since they were shown: nothing was saved"
    assert sha(path) == before
    at = defer(at)                                                      # the form now holds what is shown
    assert at.success and len(rows(path)) == 1


def test_the_form_saves_what_is_shown_after_the_flags_changed_while_it_was_open(paths):
    path = paths["workspace"]
    at = open_form(open_page())
    backend_change(path, 8, "3.13")                                     # another reason appears meanwhile
    at.text_area(key=k(2, "reason")).set_value("typed after the change")
    at.run()                                                            # the page now shows both reasons
    assert "Server Orion" in text(ok(at))
    at = defer(at)
    assert [s.proto.title for s in at.success] == ["Review later: M2"], body(at.error)
    c = db.connect(path)
    shown = rl.flag_state(c, 2)
    c.close()
    assert len(shown.components) == 2 and rows(path)[0]["fingerprint"] == shown.fingerprint


def test_a_result_for_another_store_is_never_shown(paths):
    at = defer(open_form(open_page()))
    assert at.success
    at.session_state[review_later.OUTCOME_KEY].store = state.MY_MEMORY
    at.run()
    no_success(ok(at))


def test_the_deferral_survives_a_restart(paths):
    defer(open_form(open_page()), reason="after the window")
    st.cache_resource.clear()                                           # a new server process: nothing cached
    at = open_page()
    assert keys(at) == deferred_card(2) + card(3) + [PICKER_OPEN]
    assert "**Review later** · deferred on" in text(at) and "after the window" in text(at)
    no_success(at)


# ---------------- Review now ----------------

def test_review_now_removes_the_mark_and_confirms_nothing(paths):
    path = paths["workspace"]
    at = defer(open_form(open_page()))
    before, page_before = others(path), metrics(at)
    at.button(key=k(2, "reopen")).click().run()
    assert [s.proto.title for s in ok(at).success] == ["Review reopened: M2"]
    assert "Nothing was confirmed" in body(at.success)
    assert [r["event"] for r in rows(path)] == ["deferred", "reopened"]
    assert others(path) == before and metrics(at) == page_before and status(path, 2) == "active"
    assert keys(at) == [review_later.PREFIX + "dismiss"] + card(2) + card(3) + [PICKER_OPEN]
    assert "**Review later** · deferred on" not in text(at)


def test_review_now_is_one_record_even_when_clicked_from_a_stale_page(paths):
    path = paths["workspace"]
    at = defer(open_form(open_page()))
    other = open_page()                                                 # a second tab showing the same deferral
    at.button(key=k(2, "reopen")).click().run()
    other.button(key=k(2, "reopen")).click().run()
    assert ok(other).error and other.error[0].proto.title == "Not marked 'review later' any more: nothing was saved"
    assert [r["event"] for r in rows(path)] == ["deferred", "reopened"]


# ---------------- Still True and It changed stay available ----------------

def test_still_true_on_a_deferred_memory_saves_and_ends_the_deferral(paths):
    path = paths["workspace"]
    at = defer(open_form(open_page()))
    at.button(key=still_true.key(2, "open")).click().run()
    at.text_input(key=still_true.key(2, "source")).set_value("Ops Wiki")
    at.text_area(key=still_true.key(2, "explanation")).set_value(GOOD)
    at.run()
    at.button(key=still_true.key(2, "check")).click().run()
    at.button(key=still_true.key(2, "confirm")).click().run()
    assert any(s.proto.title == "Confirmed: M2 is still true" for s in ok(at).success), [s.proto.title for s in at.success]
    assert rl.deferral_status(db.connect(path), 2).state == rl.INACTIVE
    assert len(rows(path)) == 1                                         # nothing appended for it


def test_it_changed_on_a_deferred_memory_saves_and_shows_why_it_no_longer_applies(paths):
    path = paths["workspace"]
    at = defer(open_form(open_page(), 3), 3)
    at.button(key=it_changed.key(it_changed.CARD, 2, "open")).click().run()
    backend_change(path, 8, "3.13")
    at = open_page()
    assert "An earlier 'review later'" in text(at) and "no longer applies" in text(at)
    assert k(3, "open") in keys(at) and k(3, "reopen") not in keys(at)    # it can be deferred again


def test_one_form_per_card_but_forms_of_different_memories_coexist(paths):
    at = open_form(open_page())
    at.text_area(key=k(2, "reason")).set_value("half typed")
    at.run()
    at.button(key=still_true.key(3, "open")).click().run()              # another memory: both stay open
    assert ok(at).session_state[review_later.OPEN_KEY] == 2 and at.button(key=still_true.key(3, "check"))
    assert at.text_area(key=k(2, "reason")).value == "half typed"
    at = open_page()
    at.button(key=still_true.key(2, "open")).click().run()              # Still true open: no Review later there
    assert k(2, "open") not in keys(ok(at)) and k(3, "open") in keys(at)


def test_a_review_later_form_closes_when_still_true_opens_for_that_memory(paths, monkeypatch):
    at = open_form(open_page())
    at.session_state[still_true.OPEN_KEY] = 2                           # as another tab's click would leave it
    at.run()
    assert review_later.OPEN_KEY not in ok(at).session_state and k(2, "confirm") not in keys(at)


def test_opening_it_changed_from_the_picker_closes_review_later_for_that_memory(paths):
    at = open_form(open_page())
    at.selectbox(key=it_changed.PICK_KEY).set_value(2).run()
    at.button(key=PICKER_OPEN).click().run()
    assert review_later.OPEN_KEY not in ok(at).session_state and k(2, "confirm") not in keys(at)
    assert it_changed.key(it_changed.PICKER, 2, "check") in keys(at)


def test_opening_review_later_closes_an_it_changed_picker_form_for_that_memory(paths):
    at = open_page()
    at.selectbox(key=it_changed.PICK_KEY).set_value(2).run()
    at.button(key=PICKER_OPEN).click().run()
    assert it_changed.key(it_changed.PICKER, 2, "check") in keys(ok(at)) and k(2, "open") in keys(at)
    at = open_form(at)
    assert it_changed.OPEN_KEY not in at.session_state and k(2, "confirm") in keys(at)
    assert it_changed.key(it_changed.PICKER, 2, "check") not in keys(at)


def test_an_open_it_changed_card_form_hides_review_later_on_that_card_only(paths):
    at = open_page()
    at.button(key=it_changed.key(it_changed.CARD, 2, "open")).click().run()
    assert k(2, "open") not in keys(ok(at)) and k(3, "open") in keys(at)


# ---------------- workspaces and older databases ----------------

def test_switching_workspace_clears_the_form_and_the_result(paths):
    at = defer(open_form(open_page()))
    at = open_form(at, 3)
    at.sidebar.radio(key=state.WORKSPACE_KEY).set_value(state.STANDARD).run()
    no_success(ok(at))
    assert not [key for key in at.session_state if str(key).startswith(state.ACTION_STATE_PREFIX)]
    at.sidebar.radio(key=state.WORKSPACE_KEY).set_value(state.DEPENDENCY).run()
    at.switch_page(PAGE).run()
    no_success(ok(at))
    assert keys(at) == deferred_card(2) + card(3) + [PICKER_OPEN] and not at.text_area


def test_a_deferral_held_for_another_store_is_never_saved(paths, monkeypatch):
    at = open_form(open_page())
    before = {n: sha(p) for n, p in paths.items()}
    monkeypatch.setattr(review_later, "_store", lambda: state.MY_MEMORY)
    at = defer(at)
    no_success(at)
    assert {n: sha(p) for n, p in paths.items()} == before


def test_other_workspaces_never_offer_it(paths):
    before = {n: sha(paths[n]) for n in ("mine", "sandbox")}
    at = AppTest.from_file(str(APP), default_timeout=60).run()
    for workspace in (state.STANDARD,):
        at.sidebar.radio(key=state.WORKSPACE_KEY).set_value(workspace).run()
        assert not [b for b in keys(ok(at)) if str(b).startswith(review_later.PREFIX)]
    assert {n: sha(paths[n]) for n in ("mine", "sandbox")} == before


@pytest.fixture
def version_0(tmp_path, monkeypatch):
    saved = schema.MIGRATIONS
    monkeypatch.setattr(schema, "MIGRATIONS", ())
    try:
        paths = make(tmp_path, monkeypatch, 2)
    finally:
        monkeypatch.setattr(schema, "MIGRATIONS", saved)
    yield paths
    st.cache_resource.clear()


def test_a_version_0_workspace_explains_why_it_is_unavailable_and_is_never_changed(version_0):
    path = version_0["workspace"]
    before = sha(path)
    at = open_page()
    assert "schema version 0" in text(at) and "never migrates" in text(at)
    expected = [still_true.key(2, "open"), it_changed.key(it_changed.CARD, 2, "open"),
                still_true.key(3, "open"), it_changed.key(it_changed.CARD, 3, "open"), PICKER_OPEN]
    assert keys(at) == expected                                         # Still true and It changed are unaffected
    at.run()
    st.cache_resource.clear()
    assert sha(path) == before
    c = sqlite3.connect(str(path))
    assert schema.version(c) == 0
    assert c.execute("SELECT COUNT(*) FROM sqlite_master WHERE name = 'review_deferrals'").fetchone()[0] == 0
    c.close()
