"""Regression tests for corrections and the timeline.

C1: a value correction with a written date must not overlap a past period.
"""
import pytest

from memorymesh import db
from memorymesh.engine import decide
from memorymesh.memory import UnsafeReviewAction, ingest, open_reviews, resolve_review
from memorymesh.models import Claim
from test_dates import assert_timeline_consistent
from test_review_safety import snapshot


@pytest.fixture
def conn():
    c = db.connect(":memory:")
    yield c
    assert_timeline_consistent(c)
    c.close()


def add(conn, text, observed, source="Ops Wiki"):
    report = ingest(conn, text, source, "verified", observed, mode="rules")
    assert not report.error, report.error
    return ", ".join(f"{o.decision.decision}/{o.decision.sub_type}" for o in report.outcomes)


def as_of(conn, day):
    from memorymesh.retrieval import ask
    return [r["value"] for r in ask(conn, f"What Python version did Server C use in production on {day}?").facts]


def statuses(conn):
    return {r["value"]: r["status"] for r in conn.execute("SELECT value, status FROM memories")}


@pytest.fixture
def history(conn):
    """3.10 from 2025-01-10 (estimated) until 2026-06-01, then 3.12 from 2026-06-01."""
    add(conn, "Server C uses Python 3.10 in production.", "2025-01-10")
    add(conn, "On 2026-06-01, Server C migrated to Python 3.12 in production.", "2026-06-03")
    return conn


# ---------------- C1: the reproduced case ----------------

def test_c1_dated_correction_inside_a_past_period_goes_to_review(history):
    got = add(history, "Correction: since 2025-06-01 Server C uses Python 3.11 in production, not 3.12.",
              "2026-06-10", "SRE")
    assert got == "REVIEW/conflict"
    # nothing is rewritten: 3.12 stays current (not marked corrected), 3.10 keeps its period
    assert statuses(history) == {"3.10": "historical", "3.12": "active", "3.11": "pending_review"}
    p310 = history.execute("SELECT * FROM memories WHERE value = '3.10'").fetchone()
    assert (p310["valid_from"], p310["valid_to"]) == ("2025-01-10", "2026-06-01")
    # one value per as-of date
    assert as_of(history, "2025-08-01") == ["3.10"]
    assert as_of(history, "2026-06-05") == ["3.12"]


def test_c1_review_explains_the_clash(history):
    add(history, "Correction: since 2025-06-01 Server C uses Python 3.11 in production, not 3.12.", "2026-06-10")
    d = history.execute("SELECT * FROM decisions ORDER BY id DESC LIMIT 1").fetchone()
    assert "2025-06-01" in d["explanation"] and "M1" in d["explanation"] and "2026-06-01" in d["explanation"]


def test_c1_pending_correction_cannot_be_accepted_unsafely(history):
    """The Conflict Centre refuses Accept new (it would end 3.12 before it started) and keeps memory intact."""
    add(history, "Correction: since 2025-06-01 Server C uses Python 3.11 in production, not 3.12.", "2026-06-10")
    pid = open_reviews(history)[0]["id"]
    before = snapshot(history)
    for choice in ("accept_new", "keep_both"):
        with pytest.raises(UnsafeReviewAction):
            resolve_review(history, pid, choice)
    assert snapshot(history) == before
    assert resolve_review(history, pid, "keep_existing").decision == "REJECT"
    assert statuses(history)["3.12"] == "active"


# ---------------- Corrections that do not clash keep the existing behaviour ----------------

def test_dated_correction_starting_where_the_past_period_ends_still_replaces(history):
    got = add(history, "Correction: since 2026-06-01 Server C uses Python 3.11 in production, not 3.12.",
              "2026-06-10")
    assert got == "REPLACE/correction"
    assert statuses(history) == {"3.10": "historical", "3.12": "corrected", "3.11": "active"}
    assert as_of(history, "2025-08-01") == ["3.10"]
    assert as_of(history, "2026-06-05") == ["3.11"]


def test_undated_correction_still_replaces(history):
    assert add(history, "Correction: Server C uses Python 3.11 in production, not 3.12.", "2026-06-10") \
        == "REPLACE/correction"
    assert statuses(history)["3.11"] == "active"
    assert as_of(history, "2025-08-01") == ["3.10"]


def test_dated_correction_without_any_history_still_replaces(conn):
    add(conn, "Server C uses Python 3.12 in production.", "2026-06-01")
    assert add(conn, "Correction: since 2025-06-01 Server C uses Python 3.11 in production, not 3.12.",
               "2026-06-10") == "REPLACE/correction"


# ---------------- Engine-level: unknown starts and refined rows ----------------

CURRENT = {"id": 3, "value": "3.12", "scope": "production", "valid_from": "2026-06-01", "valid_from_approx": 0,
           "attribute": "python_version", "entity_name": "Server C", "source_name": "Ops", "valid_to": None}


def _correction(day):
    return Claim("Server C", "python_version", "3.11", "production", day, False, "correction")


def test_engine_past_period_with_unknown_start_still_clashes():
    past = {**CURRENT, "id": 1, "value": "3.10", "valid_from": None, "valid_from_approx": 1,
            "valid_to": "2026-06-01"}
    d = decide(_correction("2026-05-01"), "normal", [CURRENT], [], history=[past])
    assert (d.decision, d.sub_type) == ("REVIEW", "conflict")
    assert "an unknown date" in d.explanation


def test_engine_row_without_end_date_is_ignored():
    """A row replaced by a more specific value has no end date and is not a past period."""
    refined = {**CURRENT, "id": 1, "value": "3.12", "valid_to": None}
    d = decide(_correction("2026-05-01"), "normal", [CURRENT], [], history=[refined])
    assert (d.decision, d.sub_type) == ("REPLACE", "correction")


# ---------------- C2: a date correction must not reverse the previous period ----------------

C2_FIX = "Correction: Server C's migration to Python 3.10 in production actually happened on 2024-03-10."


def _c2_setup(conn, exact_start):
    first = ("On 2024-09-18 Server C migrated to Python 3.8 in production." if exact_start
             else "Server C uses Python 3.8 in production.")
    add(conn, first, "2024-09-18")
    assert add(conn, "Server C was upgraded to Python 3.10 in production.", "2024-11-26") == "REPLACE/supersede"


def _row(conn, value):
    return conn.execute("SELECT * FROM memories WHERE value = ? AND status != 'pending_review'", (value,)).fetchone()


def test_c2_exact_scenario_clears_the_estimated_start(conn):
    _c2_setup(conn, exact_start=False)
    evidence_before = conn.execute("SELECT COUNT(*) FROM evidence").fetchone()[0]
    assert add(conn, C2_FIX, "2024-12-28", "SRE") == "MODIFY/date_correction"

    p38, p310 = _row(conn, "3.8"), _row(conn, "3.10")
    assert (p38["status"], p38["valid_from"], p38["valid_to"]) == ("historical", None, "2024-03-10")
    assert (p310["status"], p310["valid_from"], p310["valid_from_approx"]) == ("active", "2024-03-10", 0)

    # every change is in the history; the old start date is kept there, not invented anew
    changes = {(r["memory_id"], r["change"], r["field"], r["old_value"], r["new_value"])
               for r in conn.execute("SELECT * FROM memory_history")}
    assert (p38["id"], "start_unknown", "valid_from", "2024-09-18", None) in changes
    assert (p38["id"], "date_corrected", "valid_to", "2024-11-26", "2024-03-10") in changes
    assert (p310["id"], "date_corrected", "valid_from", "2024-11-26", "2024-03-10") in changes

    # sources and evidence are kept, and the correcting source is added as evidence
    assert conn.execute("SELECT COUNT(*) FROM evidence").fetchone()[0] == evidence_before + 1
    assert db.memory_sources(conn, p310["id"]) == ["Ops Wiki", "SRE"]
    assert db.memory_sources(conn, p38["id"]) == ["Ops Wiki"]

    assert as_of(conn, "2024-06-01") == ["3.10"]
    assert as_of(conn, "2024-01-01") == []        # 3.8's start is unknown: MemoryMesh does not guess


def test_c2_exact_start_goes_to_review_and_changes_nothing(conn):
    _c2_setup(conn, exact_start=True)
    before = {r["id"]: tuple(r) for r in conn.execute("SELECT * FROM memories")}
    assert add(conn, C2_FIX, "2024-12-28", "SRE") == "REVIEW/conflict"

    after = {r["id"]: tuple(r) for r in conn.execute("SELECT * FROM memories")}
    assert {k: after[k] for k in before} == before               # existing memories untouched
    assert [r["status"] for r in conn.execute("SELECT status FROM memories WHERE id NOT IN (%s)"
                                               % ",".join(map(str, before)))] == ["pending_review"]
    d = conn.execute("SELECT explanation FROM decisions ORDER BY id DESC LIMIT 1").fetchone()
    assert "2024-09-18" in d["explanation"] and "cannot end on 2024-03-10" in d["explanation"]
    assert as_of(conn, "2024-10-01") == ["3.8"]


def test_c2_review_cannot_be_accepted_into_a_reversed_period(conn):
    _c2_setup(conn, exact_start=True)
    add(conn, C2_FIX, "2024-12-28")
    pid = open_reviews(conn)[0]["id"]
    before = snapshot(conn)
    for choice in ("accept_new", "keep_both"):
        with pytest.raises(UnsafeReviewAction):
            resolve_review(conn, pid, choice)
    assert snapshot(conn) == before
    assert resolve_review(conn, pid, "keep_existing").decision == "REJECT"


@pytest.mark.parametrize("exact_start, expected", [(False, "MODIFY/date_correction"), (True, "REVIEW/conflict")])
def test_c2_start_on_the_corrected_date_is_treated_like_after(conn, exact_start, expected):
    """Boundary: ending exactly where it starts would leave an empty period."""
    _c2_setup(conn, exact_start)
    fix = C2_FIX.replace("2024-03-10", "2024-09-18")
    assert add(conn, fix, "2024-12-28") == expected
    if not exact_start:
        assert _row(conn, "3.8")["valid_from"] is None


# ---------------- Valid date corrections keep working ----------------

def test_date_correction_after_the_previous_start_keeps_it(history):
    """Demo-style correction: 3.12 actually started 2026-05-25. 3.10's estimated start is still valid."""
    assert add(history, "Correction: Server C's migration to Python 3.12 in production actually happened "
                        "on 2026-05-25.", "2026-06-10") == "MODIFY/date_correction"
    p310, p312 = _row(history, "3.10"), _row(history, "3.12")
    assert (p310["valid_from"], p310["valid_from_approx"], p310["valid_to"]) == ("2025-01-10", 1, "2026-05-25")
    assert p312["valid_from"] == "2026-05-25"
    assert not history.execute("SELECT 1 FROM memory_history WHERE change = 'start_unknown'").fetchone()
    assert as_of(history, "2026-05-28") == ["3.12"]


def test_date_correction_to_a_later_date_extends_the_previous_period(history):
    assert add(history, "Correction: Server C's migration to Python 3.12 in production actually happened "
                        "on 2026-06-05.", "2026-06-10") == "MODIFY/date_correction"
    assert _row(history, "3.10")["valid_to"] == "2026-06-05"
    assert as_of(history, "2026-06-03") == ["3.10"]


# ---------------- Engine-level ----------------

def _prev(**kw):
    return {**CURRENT, "id": 1, "value": "3.10", "valid_to": "2026-06-01", **kw}


def _date_fix(day):
    return Claim("Server C", "python_version", "3.12", "production", day, False, "correction")


@pytest.mark.parametrize("prev, expected", [
    (_prev(valid_from="2026-03-01", valid_from_approx=0), "REVIEW/conflict"),      # exact start after the fix
    (_prev(valid_from="2026-03-01", valid_from_approx=1), "MODIFY/date_correction"),  # estimate: cleared later
    (_prev(valid_from=None, valid_from_approx=1), "MODIFY/date_correction"),        # start already unknown
    (_prev(valid_from="2025-01-01", valid_from_approx=0), "MODIFY/date_correction"),  # exact start before the fix
    # not the period just before (and over before the corrected date, so not jumped over: see C3)
    (_prev(valid_from="2025-03-01", valid_from_approx=0, valid_to="2025-04-01"), "MODIFY/date_correction"),
])
def test_engine_date_correction_checks_the_period_it_cuts_short(prev, expected):
    d = decide(_date_fix("2026-02-01"), "normal", [CURRENT], [], history=[prev])
    assert f"{d.decision}/{d.sub_type}" == expected


# ---------------- C3: a date correction must not jump over earlier periods ----------------

C3_FIX = "Correction: Server C's migration to Python 3.12 in production actually happened on 2025-03-01."
C3_STEPS = {
    "all_written": [("On 2025-01-01 Server C migrated to Python 3.9 in production.", "2025-01-02"),
                    ("On 2025-06-01 Server C migrated to Python 3.10 in production.", "2025-06-02")],
    "3.10_estimated": [("On 2025-01-01 Server C migrated to Python 3.9 in production.", "2025-01-02"),
                       ("Server C was upgraded to Python 3.10 in production.", "2025-06-01")],
    "3.9_and_3.10_estimated": [("Server C uses Python 3.9 in production.", "2025-01-01"),
                               ("Server C was upgraded to Python 3.10 in production.", "2025-06-01")],
}


def _c3_setup(conn, variant):
    for text, observed in C3_STEPS[variant]:
        add(conn, text, observed)
    add(conn, "On 2026-01-01 Server C migrated to Python 3.12 in production.", "2026-01-02")


def _memories(conn):
    return {r["id"]: tuple(r) for r in conn.execute("SELECT * FROM memories")}


@pytest.mark.parametrize("variant", list(C3_STEPS))
def test_c3_correction_jumping_over_a_past_period_goes_to_review(conn, variant):
    """The exact C3 scenario ('all_written') and the variants C2 alone used to apply."""
    _c3_setup(conn, variant)
    before = _memories(conn)
    history_before = conn.execute("SELECT COUNT(*) FROM memory_history").fetchone()[0]
    assert add(conn, C3_FIX, "2026-02-01", "SRE") == "REVIEW/conflict"

    after = _memories(conn)
    assert {k: after[k] for k in before} == before                 # 3.9, 3.10 and 3.12 untouched
    assert [after[k][-5] for k in set(after) - set(before)] == ["pending_review"]   # only the claim added
    assert not conn.execute("SELECT 1 FROM memory_history WHERE change IN "
                            "('start_unknown', 'date_corrected')").fetchone()
    assert conn.execute("SELECT COUNT(*) FROM memory_history").fetchone()[0] == history_before + 1


def test_c3_as_of_before_during_and_after_the_affected_periods(conn):
    _c3_setup(conn, "all_written")
    add(conn, C3_FIX, "2026-02-01")
    assert as_of(conn, "2024-12-01") == []          # before any period
    assert as_of(conn, "2025-02-01") == ["3.9"]     # before the corrected date
    assert as_of(conn, "2025-04-01") == ["3.9"]     # after the corrected date, inside 3.9
    assert as_of(conn, "2025-08-01") == ["3.10"]    # inside 3.10
    assert as_of(conn, "2026-02-01") == ["3.12"]    # current


def test_c3_explanation_names_every_jumped_period(conn):
    add(conn, "On 2024-01-01 Server C migrated to Python 3.8 in production.", "2024-01-02")
    _c3_setup(conn, "3.10_estimated")
    fix = C3_FIX.replace("2025-03-01", "2024-06-01")
    assert add(conn, fix, "2026-02-01") == "REVIEW/conflict"
    text = conn.execute("SELECT explanation FROM decisions ORDER BY id DESC LIMIT 1").fetchone()[0]
    ids = {r["value"]: r["id"] for r in conn.execute("SELECT id, value FROM memories")}
    assert f"M{ids['3.8']} " in text and f"M{ids['3.9']} " in text       # both jumped periods
    assert "2024-01-01 to 2025-01-01" in text and "2025-01-01 to 2025-06-01" in text


def test_c3_review_actions_are_safe(conn):
    _c3_setup(conn, "3.10_estimated")
    add(conn, C3_FIX, "2026-02-01")
    pid = open_reviews(conn)[0]["id"]
    before = snapshot(conn)
    for choice in ("accept_new", "keep_both"):
        with pytest.raises(UnsafeReviewAction):
            resolve_review(conn, pid, choice)
    assert snapshot(conn) == before
    assert resolve_review(conn, pid, "keep_existing").decision == "REJECT"
    assert as_of(conn, "2025-04-01") == ["3.9"]


# ---------------- Corrections that stay inside the period before remain valid ----------------

@pytest.mark.parametrize("variant", ["all_written", "3.10_estimated"])
def test_c3_correction_within_the_period_before_still_applies(conn, variant):
    _c3_setup(conn, variant)
    fix = C3_FIX.replace("2025-03-01", "2025-09-01")
    assert add(conn, fix, "2026-02-01") == "MODIFY/date_correction"
    p310 = conn.execute("SELECT * FROM memories WHERE value = '3.10'").fetchone()
    assert (p310["valid_from"], p310["valid_to"]) == ("2025-06-01", "2025-09-01")
    assert as_of(conn, "2025-04-01") == ["3.9"]
    assert as_of(conn, "2025-08-01") == ["3.10"]
    assert as_of(conn, "2025-10-01") == ["3.12"]


def test_c3_correction_ending_exactly_where_an_earlier_period_ends_is_not_a_jump(conn):
    """Boundary: 3.9 ends 2025-06-01; moving 3.12 to that date does not overlap 3.9 (C2 then
    clears 3.10's estimated start, as designed)."""
    _c3_setup(conn, "3.10_estimated")
    fix = C3_FIX.replace("2025-03-01", "2025-06-01")
    assert add(conn, fix, "2026-02-01") == "MODIFY/date_correction"
    assert as_of(conn, "2025-04-01") == ["3.9"]
    assert as_of(conn, "2025-06-01") == ["3.12"]


# ---------------- Engine-level ----------------

def _hist(id_, start, end, approx=0):
    return {**CURRENT, "id": id_, "value": f"v{id_}", "valid_from": start, "valid_from_approx": approx,
            "valid_to": end}


@pytest.mark.parametrize("history, expected", [
    ([_hist(1, "2025-01-01", "2025-06-01"), _hist(2, "2025-06-01", "2026-06-01", approx=1)], "REVIEW/conflict"),
    ([_hist(1, None, "2025-06-01", approx=1), _hist(2, "2025-06-01", "2026-06-01", approx=1)], "REVIEW/conflict"),
    ([_hist(1, "2025-01-01", "2025-03-01"), _hist(2, "2025-03-01", "2026-06-01", approx=1)], "MODIFY/date_correction"),
    ([_hist(1, "2025-01-01", None)], "MODIFY/date_correction"),     # refined row: no end date, ignored
])
def test_engine_date_correction_checks_every_past_period(history, expected):
    d = decide(_date_fix("2025-03-01"), "normal", [CURRENT], [], history=history)
    assert f"{d.decision}/{d.sub_type}" == expected


# ---------------- C3 edge: several past periods share the current start ----------------

def _boundary_setup(conn, same_day_twice=True):
    """3.9 (estimated), then undated upgrades received the same day: 3.9 and the empty 3.11
    period both end on 2025-10-23, where 3.12 starts. With same_day_twice=False there is
    exactly one period before 3.12."""
    add(conn, "Server C uses Python 3.9 in production.", "2025-01-10")
    if same_day_twice:
        add(conn, "Server C was upgraded to Python 3.11 in production.", "2025-10-23")
    add(conn, "Server C was upgraded to Python 3.12 in production.", "2025-10-23")


def _fix_312(day):
    return f"Correction: Server C's migration to Python 3.12 in production actually happened on {day}."


@pytest.mark.parametrize("day", ["2025-06-01", "2026-02-01"], ids=["earlier", "later"])
def test_several_periods_on_the_boundary_go_to_review(conn, day):
    _boundary_setup(conn)
    before = _memories(conn)
    assert add(conn, _fix_312(day), "2025-11-01") == "REVIEW/conflict"
    after = _memories(conn)
    assert {k: after[k] for k in before} == before                 # no period moved or cleared
    assert not conn.execute("SELECT 1 FROM memory_history WHERE change IN "
                            "('start_unknown', 'date_corrected')").fetchone()
    text = conn.execute("SELECT explanation FROM decisions ORDER BY id DESC LIMIT 1").fetchone()[0]
    assert "2 past periods end on 2025-10-23" in text and "M1 " in text and "M2 " in text


@pytest.mark.parametrize("day", ["2025-06-01", "2026-02-01"], ids=["earlier", "later"])
def test_as_of_after_the_boundary_review_is_rejected(conn, day):
    _boundary_setup(conn)
    add(conn, _fix_312(day), "2025-11-01")
    assert resolve_review(conn, open_reviews(conn)[0]["id"], "keep_existing").decision == "REJECT"
    for d, expected in [("2025-06-01", ["3.9"]), ("2025-10-22", ["3.9"]), ("2025-10-23", ["3.12"]),
                        ("2025-12-01", ["3.12"]), ("2026-03-01", ["3.12"])]:
        assert as_of(conn, d) == expected, d


def test_boundary_review_actions_stay_safe(conn):
    """Earlier move: Accept new / Keep both are refused. (Later move accepted: see next test.)"""
    _boundary_setup(conn)
    add(conn, _fix_312("2025-06-01"), "2025-11-01")
    pid = open_reviews(conn)[0]["id"]
    before = snapshot(conn)
    for choice in ("accept_new", "keep_both"):
        with pytest.raises(UnsafeReviewAction):
            resolve_review(conn, pid, choice)
    assert snapshot(conn) == before


def test_boundary_later_move_accepted_by_a_reviewer_keeps_one_value(conn):
    """Accepting the later date ends 3.12's old row where the new one starts; nothing overlaps."""
    _boundary_setup(conn)
    add(conn, _fix_312("2026-02-01"), "2025-11-01")
    resolve_review(conn, open_reviews(conn)[0]["id"], "accept_new")
    assert as_of(conn, "2025-10-22") == ["3.9"]
    assert as_of(conn, "2025-12-01") == ["3.12"]
    assert as_of(conn, "2026-03-01") == ["3.12"]


@pytest.mark.parametrize("day, prev_end", [("2025-06-01", "2025-06-01"), ("2026-02-01", "2026-02-01")],
                         ids=["earlier", "later"])
def test_exactly_one_period_before_still_corrects(conn, day, prev_end):
    _boundary_setup(conn, same_day_twice=False)
    assert add(conn, _fix_312(day), "2025-11-01") == "MODIFY/date_correction"
    p39 = conn.execute("SELECT * FROM memories WHERE value = '3.9'").fetchone()
    assert (p39["valid_from"], p39["valid_to"]) == ("2025-01-10", prev_end)
    assert as_of(conn, "2025-03-01") == ["3.9"]
    assert as_of(conn, "2026-03-01") == ["3.12"]


@pytest.mark.parametrize("history, expected", [
    ([_hist(1, "2025-01-01", "2026-06-01", approx=1), _hist(2, "2026-06-01", "2026-06-01", approx=1)],
     "REVIEW/conflict"),
    ([_hist(1, "2025-01-01", "2026-06-01", approx=1)], "MODIFY/date_correction"),
    ([_hist(1, "2025-01-01", "2026-06-01", approx=1), _hist(2, "2025-01-01", None)],   # refined row ignored
     "MODIFY/date_correction"),
])
def test_engine_counts_periods_on_the_boundary(history, expected):
    for day in ("2025-03-01", "2026-09-01"):
        d = decide(_date_fix(day), "normal", [CURRENT], [], history=history)
        assert f"{d.decision}/{d.sub_type}" == expected, day
