"""Stage 4D-3: the "It changed" action on the Impact & revalidation page (ui/it_changed.py), driven through the
real app with AppTest. Temporary databases only; rules extraction; no network; data/ is never opened.

The Dependency workspace holds the guided scenario after Act 2 (M2 and M3 flagged by Server Orion's change from
3.11 [M1] to 3.12 [M8]), plus a known unverified source. My memory and the Demo sandbox hold their own subjects.
"""
import hashlib
import sqlite3

import pytest
import streamlit as st
from streamlit.testing.v1 import AppTest

from memorymesh import config, db, dependency_scenario as scenario, it_changed as ic
from memorymesh.memory import ingest
from ui import it_changed, review_later, state, still_true

APP = config.ROOT / "app.py"
PAGE = "app_pages/revalidation.py"
WHY = "The deployment pipeline log shows the upgrade."
CARD, PICKER = it_changed.CARD, it_changed.PICKER
PICKER_OPEN = it_changed.PREFIX + "picker_open"


# ---------------- fixtures and helpers ----------------

def note(conn, text, source="SRE Lead", trust="normal", date="2026-03-04"):
    report = ingest(conn, text, source, trust, date, mode="rules")
    assert report.error is None, report.error


def make(tmp_path, monkeypatch, upto):
    paths = {name: tmp_path / f"{name}.db" for name in ("mine", "sandbox", "workspace")}
    monkeypatch.setattr(config, "DB_PATH", paths["mine"])
    monkeypatch.setattr(config, "DEMO_DB_PATH", paths["sandbox"])
    monkeypatch.setattr(config, "DEPENDENCY_DB_PATH", paths["workspace"])
    monkeypatch.setattr(config, "EXTRACTION_MODE", "rules")
    for name, subject in (("mine", "Server Mine"), ("sandbox", "Server Sandbox")):
        c = db.connect(paths[name])
        note(c, f"{subject} uses Python 3.11 in production.", "Ops Wiki", "verified", "2026-01-04")
        c.close()
    c = db.connect(paths["workspace"])
    check = scenario.Checks(lambda line: None)
    for act in (scenario.act1, scenario.act2)[:upto]:
        act(c, check)
    assert check.ok
    with c:
        db.get_or_create_source(c, "Rumour Mill", "unverified")
    c.close()
    st.cache_resource.clear()
    return paths


@pytest.fixture
def paths(tmp_path, monkeypatch):
    yield make(tmp_path, monkeypatch, 2)
    st.cache_resource.clear()


@pytest.fixture
def act1(tmp_path, monkeypatch):
    yield make(tmp_path, monkeypatch, 1)
    st.cache_resource.clear()


def open_page() -> AppTest:
    at = AppTest.from_file(str(APP), default_timeout=60).run()
    at.sidebar.radio(key=state.WORKSPACE_KEY).set_value(state.DEPENDENCY).run()
    at.switch_page(PAGE).run()
    assert not at.exception, at.exception
    return at


def k(place, memory_id, name):
    return it_changed.key(place, memory_id, name)


def card(memory_id) -> list:
    """A flagged memory's card buttons; "Review later…" since Stage 4D-4."""
    return [still_true.key(memory_id, "open"), k(CARD, memory_id, "open"), review_later.key(memory_id, "open")]


def keys(at) -> list:
    return [b.key for b in at.button]


def ok(at):
    assert not at.exception, at.exception
    return at


def start(at, memory_id=2, place=CARD):
    if place == CARD:
        at.button(key=k(CARD, memory_id, "open")).click().run()
    else:
        at.selectbox(key=it_changed.PICK_KEY).set_value(memory_id).run()
        at.button(key=PICKER_OPEN).click().run()
    return ok(at)


def fill(at, memory_id=2, place=CARD, value="3.12", source="Config Scanner", explanation=WHY, changed_on=None):
    at.text_input(key=k(place, memory_id, "value")).set_value(value)
    at.text_input(key=k(place, memory_id, "source")).set_value(source)
    at.text_area(key=k(place, memory_id, "explanation")).set_value(explanation)
    if changed_on is not None:
        at.date_input(key=k(place, memory_id, "date")).set_value(changed_on)
    return ok(at.run())


def check(at, memory_id=2, place=CARD):
    at.button(key=k(place, memory_id, "check")).click().run()
    return ok(at)


def confirm(at, memory_id=2, place=CARD):
    at.button(key=k(place, memory_id, "confirm")).click().run()
    return ok(at)


def through_check(memory_id=2, place=CARD, **form):
    at = start(open_page(), memory_id, place)
    return check(fill(at, memory_id, place, **form), memory_id, place)


def body(alerts) -> str:
    return " ".join(a.value for a in alerts)


def text(at) -> str:
    return " ".join([m.value for m in at.markdown] + [c.value for c in at.caption] + [e.label for e in at.expander])


def dump(path) -> str:
    c = sqlite3.connect(str(path))
    try:
        return "\n".join(c.iterdump())
    finally:
        c.close()


def status(path, memory_id) -> str:
    c = sqlite3.connect(str(path))
    try:
        return c.execute("SELECT status FROM memories WHERE id = ?", (memory_id,)).fetchone()[0]
    finally:
        c.close()


def metrics(at) -> dict:
    return {m.label: m.value for m in at.metric}


def no_success(at):
    assert not at.success, body(at.success)


# ---------------- the controls ----------------

def test_every_flagged_card_and_the_side_column_offer_it(paths):
    at = open_page()
    assert keys(at) == card(2) + card(3) + [PICKER_OPEN]
    options = at.selectbox(key=it_changed.PICK_KEY).options
    assert len(options) == 4 and all(" · M" in o for o in options)      # M2, M3, M4, M8: links are not offered
    assert at.button(key=PICKER_OPEN).disabled                           # nothing chosen yet


def test_the_form_has_no_trust_choice_and_explains_new_sources(paths):
    at = start(open_page(), 2)
    assert not at.segmented_control and not [s for s in at.selectbox if s.key != it_changed.PICK_KEY]
    at.text_input(key=k(CARD, 2, "source")).set_value("Config Scanner").run()
    assert "recorded as **normal**: a named source, not independently verified" in text(at)
    at.text_input(key=k(CARD, 2, "source")).set_value("  ops   WIKI ").run()
    assert "already knows, trusted as **verified** (verified)" in text(at)
    at.text_input(key=k(CARD, 2, "source")).set_value("rumour mill").run()
    assert "not trusted" in text(at)


def test_cancel_closes_the_form(paths):
    at = start(open_page(), 2)
    assert at.text_input(key=k(CARD, 2, "value"))
    at.button(key=k(CARD, 2, "cancel")).click().run()
    assert keys(ok(at)) == card(2) + card(3) + [PICKER_OPEN] and not at.text_input


# ---------------- check, then confirm ----------------

def test_check_shows_the_change_and_the_full_forecast_and_saves_nothing(paths):
    before = dump(paths["workspace"])
    at = through_check(2)
    info = at.main.info[0]
    assert info.proto.title == "Ready to record the change"
    assert "REPLACE/supersede: M9 becomes the current value" in info.value and "Config Scanner (normal" in info.value
    shown = text(at)
    assert "**Will get another reason (1)**" in shown and "**Will no longer need revalidation (1)**" in shown
    assert "App Ledger" in shown and "the value being changed: it becomes history" in shown
    assert at.text_input(key=k(CARD, 2, "value")).disabled and k(CARD, 2, "confirm") in keys(at)
    assert dump(paths["workspace"]) == before


def test_confirm_saves_once_and_shows_the_actual_result(paths):
    at = confirm(through_check(2, changed_on="2026-03-04"))
    assert at.success[0].proto.title == "Saved: M2 changed", body(at.error)
    shown = body(at.success)
    assert "M9" in shown and "2026-03-04" in shown and "Config Scanner (normal: a named source" in shown
    assert "**Got another reason (1)**" in text(at) and "**No longer need revalidation (1)**" in text(at)
    assert status(paths["workspace"], 2) == "historical" and status(paths["workspace"], 9) == "active"
    assert metrics(at)["Need revalidation"] == "1"                     # the fresh trace: only M3 now
    assert keys(at) == [it_changed.PREFIX + "dismiss"] + card(3) + [PICKER_OPEN] and not at.text_input
    at.run()
    assert at.success[0].proto.title == "Saved: M2 changed"           # a later rerun still shows it
    at.button(key=it_changed.PREFIX + "dismiss").click().run()
    no_success(ok(at))


def test_an_upstream_change_from_the_picker_adds_reasons(paths):
    at = confirm(through_check(8, PICKER, value="3.13", source="SRE Lead"), 8, PICKER)
    assert at.success[0].proto.title == "Saved: M8 changed", body(at.error)
    assert "**Got another reason (2)**" in text(at)
    assert metrics(at) == {"Need revalidation": "2", "Changes responsible": "2", "Impact paths": "4",
                           "Already revalidated": "0"}


def test_before_any_change_the_picker_is_offered_and_new_flags_are_shown(act1):
    at = open_page()
    assert "No watched value has changed yet" in text(at) and keys(at) == [PICKER_OPEN]
    at = confirm(check(fill(start(at, 1, PICKER), 1, PICKER, source="SRE Lead", changed_on="2026-03-01"), 1, PICKER),
                 1, PICKER)
    assert at.success[0].proto.title == "Saved: M1 changed", body(at.error)
    assert "**Now need revalidation (2)**" in text(at) and metrics(at)["Need revalidation"] == "2"


@pytest.mark.parametrize("form, title, word", [
    ({"value": "3.11"}, "New value not accepted: nothing was saved", "already has"),
    ({"source": "Rumour Mill"}, "Source not accepted: nothing was saved", "not trusted"),
    ({"explanation": "I think it moved to 3.12."}, "Explanation not accepted: nothing was saved", "uncertain"),
])
def test_refusals_are_shown_on_the_form_and_nothing_is_saved(paths, form, title, word):
    before = dump(paths["workspace"])
    at = through_check(2, **form)
    assert [e.proto.title for e in at.error] == [title] and word in body(at.error)
    assert k(CARD, 2, "confirm") not in keys(at) and not at.text_input(key=k(CARD, 2, "value")).disabled
    assert dump(paths["workspace"]) == before


def test_edit_unlocks_the_form_without_saving(paths):
    at = through_check(2)
    at.button(key=k(CARD, 2, "edit")).click().run()
    assert not ok(at).text_input(key=k(CARD, 2, "value")).disabled and k(CARD, 2, "confirm") not in keys(at)


def test_a_stale_check_is_refused_at_confirm(paths):
    at = through_check(2)
    c = db.connect(paths["workspace"])
    note(c, "App Atlas uses Python 3.11 in staging.")
    c.close()
    before = dump(paths["workspace"])
    at = confirm(at)
    no_success(at)
    assert at.error[0].proto.title == "Memory changed since the check: nothing was saved"
    assert dump(paths["workspace"]) == before


def test_a_trace_failing_after_the_save_is_reported_as_saved(paths, monkeypatch):
    monkeypatch.setattr(ic, "_actual_after", lambda writer: (_ for _ in ()).throw(sqlite3.OperationalError("io")))
    at = confirm(through_check(2))
    assert at.success[0].proto.title == "Saved: M2 changed"
    assert "could not be worked out" in body(at.warning) and status(paths["workspace"], 2) == "historical"


# ---------------- one form per memory; Still True and It changed do not interfere ----------------

def test_an_open_still_true_form_hides_it_changed_on_that_card_only(paths):
    at = open_page()
    at.button(key=still_true.key(2, "open")).click().run()
    assert k(CARD, 2, "open") not in keys(ok(at)) and still_true.key(2, "check") in keys(at)
    assert card(3) == [b for b in keys(at) if b in card(3)]              # M3 still offers both
    at.button(key=still_true.key(2, "cancel")).click().run()
    assert keys(ok(at)) == card(2) + card(3) + [PICKER_OPEN]


def test_an_open_it_changed_form_hides_still_true_on_that_card(paths):
    at = start(open_page(), 2)
    assert still_true.key(2, "open") not in keys(at) and k(CARD, 2, "check") in keys(at)


def test_opening_it_changed_from_the_picker_closes_still_true_for_that_memory(paths):
    at = open_page()
    at.button(key=still_true.key(2, "open")).click().run()
    at.text_input(key=still_true.key(2, "source")).set_value("Ops Wiki").run()
    at = start(at, 2, PICKER)
    assert still_true.OPEN_KEY not in at.session_state and k(PICKER, 2, "check") in keys(at)
    assert still_true.key(2, "check") not in keys(at)


def test_opening_still_true_closes_an_it_changed_form_for_that_memory(paths):
    at = start(open_page(), 2, PICKER)
    at.button(key=still_true.key(2, "open")).click().run()
    assert it_changed.OPEN_KEY not in ok(at).session_state and k(PICKER, 2, "check") not in keys(at)
    assert still_true.key(2, "check") in keys(at)


def test_it_changed_waits_while_a_still_true_confirmation_of_that_memory_is_saving(paths):
    at = open_page()
    at.button(key=still_true.key(3, "open")).click().run()
    at.text_input(key=still_true.key(3, "source")).set_value("Ops Wiki")
    at.text_area(key=still_true.key(3, "explanation")).set_value(
        "I checked the current deployment configuration and this version is still in use.")
    at.run()
    at.button(key=still_true.key(3, "check")).click().run()
    assert ok(at).session_state[still_true.HELD_KEY][3].claim()        # being saved in another run
    at = start(at, 3, PICKER)
    assert it_changed.OPEN_KEY not in at.session_state and "is being saved" in text(at)


@pytest.mark.parametrize("gap, again", [(5, True), (0, False)])
def test_both_banners_can_be_shown_without_mixing(paths, monkeypatch, gap, again):
    """Still True on M3 at 10:00:00, then App Nimbus's change at 10:00:00 + gap. A change recorded in the same
    second as the confirmation counts as covered by it (dependency_impact's existing 'at or after' rule)."""
    import datetime
    today = datetime.date.today().isoformat()
    clock = {"now": f"{today}T10:00:00"}
    monkeypatch.setattr(db, "now_iso", lambda: clock["now"])
    at = open_page()
    at.button(key=still_true.key(3, "open")).click().run()
    at.text_input(key=still_true.key(3, "source")).set_value("Ops Wiki")
    at.text_area(key=still_true.key(3, "explanation")).set_value(
        "I checked the current deployment configuration and this version is still in use.")
    at.run()
    at.button(key=still_true.key(3, "check")).click().run()
    at.button(key=still_true.key(3, "confirm")).click().run()
    clock["now"] = f"{today}T10:00:0{gap}"
    at = confirm(check(fill(start(ok(at), 2), 2), 2), 2)
    # Still True's banner is its own: when App Nimbus's change flags M3 again, it says so (it never hides it)
    if again:
        assert [w.proto.title for w in at.warning if w.proto.title] == ["Confirmed, but M3 is flagged again"]
        assert [s.proto.title for s in at.success] == ["Saved: M2 changed"]
        assert "**Now need revalidation (1)**" in text(at)
    else:
        assert [s.proto.title for s in at.success] == ["Confirmed: M3 is still true", "Saved: M2 changed"]
        assert "**Now need revalidation" not in text(at)


# ---------------- workspaces ----------------

def test_the_standard_workspace_has_no_it_changed_controls(paths):
    at = AppTest.from_file(str(APP), default_timeout=60).run()
    for store in (state.MY_MEMORY, state.DEMO_SANDBOX):
        at.sidebar.radio(key=state.STORE_KEY).set_value(store).run()
        assert not at.exception
        assert not [b for b in keys(at) if b and b.startswith(it_changed.PREFIX)]


def test_switching_workspace_clears_forms_checks_and_results(paths):
    at = confirm(through_check(2))
    assert at.success
    at = start(at, 3)
    at.sidebar.radio(key=state.WORKSPACE_KEY).set_value(state.STANDARD).run()
    assert not ok(at).success
    assert not [key for key in at.session_state if str(key).startswith(state.ACTION_STATE_PREFIX)]
    at.sidebar.radio(key=state.WORKSPACE_KEY).set_value(state.DEPENDENCY).run()
    at.switch_page(PAGE).run()
    no_success(ok(at))
    assert keys(at) == card(3) + [PICKER_OPEN] and not at.text_input


def test_a_check_held_for_another_store_cannot_be_confirmed(paths, monkeypatch):
    at = through_check(2)
    before = {n: dump(p) for n, p in paths.items()}
    monkeypatch.setattr(it_changed, "_store", lambda: state.MY_MEMORY)  # the store shown when the click lands
    at.button(key=k(CARD, 2, "confirm")).click().run()
    no_success(ok(at))
    assert "checked on another database" in body(at.error)
    assert {n: dump(p) for n, p in paths.items()} == before


def test_a_result_for_another_store_is_never_shown(paths):
    at = confirm(through_check(2))
    assert at.success
    at.session_state[it_changed.OUTCOME_KEY].store = state.MY_MEMORY
    at.run()
    no_success(ok(at))


def test_a_change_writes_only_the_dependency_workspace(paths):
    before = {n: hashlib.sha256(p.read_bytes()).hexdigest() for n, p in paths.items()}
    confirm(through_check(2))
    st.cache_resource.clear()
    after = {n: hashlib.sha256(p.read_bytes()).hexdigest() for n, p in paths.items()}
    assert [n for n in paths if after[n] != before[n]] == ["workspace"]


def test_check_never_drops_a_change_that_is_being_saved(monkeypatch):
    """Second layer behind the form (which draws no Check button while saving): the Check callback itself leaves a
    change that is being saved, and its result, alone."""
    import types
    result = it_changed._Result(state.DEPENDENCY_WORKSPACE, CARD, {"memory_id": 2})
    assert result.claim()                                                # claimed, not finished: being saved
    session = {it_changed.HELD_KEY: (state.DEPENDENCY_WORKSPACE, CARD, 2, object(), result),
               it_changed.OUTCOME_KEY: result}
    monkeypatch.setattr(it_changed, "st", types.SimpleNamespace(session_state=session))
    monkeypatch.setattr(ic, "prepare_it_changed", lambda *a, **k: pytest.fail("nothing may be checked"))
    it_changed._check(CARD, 2)
    assert session[it_changed.HELD_KEY][4] is result and session[it_changed.OUTCOME_KEY] is result
