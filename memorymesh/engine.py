"""The five-decision engine: the heart of MemoryMesh.

It answers one question: "a new claim has arrived; what should happen to memory?"

It is pure Python rules, with no AI and no database access, so the same input
always gives the same decision and every decision can be explained.

The rules are checked IN ORDER. The first rule that matches decides.

  1. Text tries to give the system orders           -> REJECT  (policy)
  2. We cannot tell which thing the claim is about   -> REVIEW  (entity_unclear)
  3. The claim has no value                          -> REVIEW  (incomplete)
     The text says the value is NOT true             -> REVIEW  (negated)
  4. It is a one-off event                           -> COEXIST (event)  - never overwrites anything
  5. Source is unverified:
        same as what we know                         -> MODIFY  (reinforce)
        contradicts what we know                     -> REJECT  (low_credibility)
        nothing to compare with                      -> REVIEW  (unverified_new)
  6. The writer is unsure ("I think...")             -> REVIEW  (uncertain)
  7. Context does not line up (general vs prod)      -> REVIEW  (scope_unclear)
  8. Nothing stored yet for this entity+attribute+scope:
        other scopes exist                           -> COEXIST (different_scope)
        other entities have this attribute           -> COEXIST (different_entity)
        otherwise                                    -> COEXIST (new_fact)
  9. Something IS stored for the same entity+attribute+scope:
        multi-valued attribute, new value            -> COEXIST (multi_value)
        same value, correction with a new date       -> MODIFY  (date_correction)
          several past periods end where it starts   -> REVIEW  (conflict)
          new date jumps over an earlier past period -> REVIEW  (conflict)
          exact start of the period before is cut    -> REVIEW  (conflict)
        same value                                   -> MODIFY  (reinforce)
        "changed from X" but X is not the stored one -> REVIEW  (conflict)
        more specific value (3.12 -> 3.12.4)         -> MODIFY  (refine)
        explicit correction                          -> REPLACE (correction)
          with a written date inside a past period   -> REVIEW  (conflict)
        claim dated earlier than the current fact:
          no date written in the text                -> REVIEW  (conflict)   order unknown
          change word, current start only estimated  -> REPLACE (supersede)  see "Dates" below
          fits in a gap in the history               -> COEXIST (historical) ends where the next period starts
          same value as the history at that date     -> MODIFY  (reinforce)
          change word inside a past period           -> COEXIST (historical_split)
          different value inside a past period       -> REVIEW  (conflict)
        change word or explicit later date           -> REPLACE (supersede)
        different value, no sign of change           -> REVIEW  (conflict)

Safeguard built into rule 9: a different value from the AI is NEVER enough on
its own to replace a memory. REPLACE needs a change word or an explicit date
found in the original text by signals.py, or an explicit correction.

Dates: a fact with no date written in the text gets the day it was received as an
ESTIMATED start (valid_from_approx = 1). It only means "known to be true by then",
so the real start is on or before it. An estimate never decides that something came
first. The history never has two overlapping periods for the same entity and scope.
"""
from .models import Claim, Decision
from .normalize import attribute_kind, attribute_label, is_more_specific, is_vague_entity, value_key


def _describe(row) -> str:
    """'M3 (Server A · Python version · production = 3.10, from Ops Wiki)'"""
    return (f"M{row['id']} ({row['entity_name']} · {attribute_label(row['attribute'])} · "
            f"{row['scope']} = {row['value']}, from {row['source_name']})")


def _backdated(claim: Claim, new_key: str, current, history: list, what: str, signal_note: str) -> Decision:
    """A claim with a written date that is before the current fact: fit it into the history.

    history holds the HISTORICAL memories for the same entity, attribute and scope that
    have an end date. The result never overlaps an existing period.
    """
    day = claim.valid_from
    covering = [r for r in history
                if (r["valid_from"] is None or r["valid_from"] <= day) and day < r["valid_to"]]
    if covering:
        past = max(covering, key=lambda r: (r["valid_from"] or "", r["id"]))
        if value_key(past["attribute"], past["value"]) == new_key:
            return Decision("MODIFY", "reinforce", past["id"],
                            f"On {day} memory already holds the same value: {_describe(past)}, valid "
                            f"{past['valid_from'] or 'from an unknown date'} to {past['valid_to']}. "
                            "This source is added as extra evidence for that period.")
        if claim.claim_type == "update" and past["valid_from"] is not None and past["valid_from"] < day:
            return Decision("COEXIST", "historical_split", past["id"],
                            f"The text says the value changed to '{claim.value}' on {day}, which falls inside "
                            f"the past period of {_describe(past)} ({past['valid_from']} to {past['valid_to']})."
                            f"{signal_note} That period now ends on {day}, and '{claim.value}' is stored as "
                            f"history from {day} to {past['valid_to']}. The current value does not change.",
                            valid_to=past["valid_to"])
        return Decision("REVIEW", "conflict", past["id"],
                        f"The claim ({what}, dated {day}) contradicts the history: {_describe(past)} was "
                        f"valid from {past['valid_from'] or 'an unknown date'} to {past['valid_to']}, and "
                        "nothing in the text says the value changed. A human must decide.")

    later = [r for r in list(history) + [current] if r["valid_from"] and r["valid_from"] > day]
    following = min(later, key=lambda r: (r["valid_from"], r["id"]))
    estimated = " (an estimated date)" if following["valid_from_approx"] else ""
    return Decision("COEXIST", "historical", following["id"],
                    f"The claim is dated {day}, before {_describe(following)} which starts "
                    f"{following['valid_from']}{estimated}. It is stored as history, valid until "
                    f"{following['valid_from']} at the latest, and does not change the current value.",
                    valid_to=following["valid_from"])


def decide(claim: Claim, source_trust: str, same_scope: list, other_scopes: list,
           other_entities_have_attribute: bool = False, history: list = ()) -> Decision:
    """Decide what to do with a new claim.

    claim          - the new fact (already cleaned by extractor.finalize_claim)
    source_trust   - 'verified', 'normal' or 'unverified'
    same_scope     - ACTIVE memories with the same entity, attribute and scope
    other_scopes   - ACTIVE memories with the same entity and attribute but another scope
    other_entities_have_attribute - True if another entity already has this attribute
    history        - HISTORICAL memories with the same entity, attribute and scope
    """
    what = f"{claim.entity} · {attribute_label(claim.attribute)} · {claim.scope} = {claim.value}"
    kind = attribute_kind(claim.attribute)
    new_key = value_key(claim.attribute, claim.value)
    signal_note = f" Signals found in the text: {'; '.join(claim.signals)}." if claim.signals else ""

    # Rule 1: instructions hidden inside the text are never obeyed
    if claim.injection:
        return Decision("REJECT", "policy", None,
                        f"The text tries to instruct the memory system.{signal_note} "
                        "Text is treated as data, never as commands, so the claim is rejected "
                        "and memory is unchanged.")

    # Rule 2: unclear entity
    if is_vague_entity(claim.entity):
        return Decision("REVIEW", "entity_unclear", None,
                        f"The claim does not say clearly which thing it is about ('{claim.entity}'). "
                        "Guessing could damage the wrong memory, so a human must decide.")

    # Rule 3: missing value
    if not new_key:
        return Decision("REVIEW", "incomplete", None,
                        "The claim has no usable value, so it cannot be compared or stored safely.")

    # Rule 3b: negative statements ("is not running 3.12") are never stored as positive facts
    if claim.negated:
        return Decision("REVIEW", "negated", same_scope[0]["id"] if same_scope else None,
                        f"The text says '{claim.value}' is NOT true.{signal_note} MemoryMesh Lite does not "
                        "turn negative statements into facts automatically, so a human must decide.")

    # Rule 4: one-off events are stored alongside facts and never replace them
    if kind == "event" or claim.claim_type == "event":
        return Decision("COEXIST", "event", None,
                        f"'{claim.value}' is a one-off event. Events are recorded separately and do "
                        "not change long-term facts or preferences.")

    same_value_rows = [r for r in same_scope if value_key(r["attribute"], r["value"]) == new_key]
    different_rows = [r for r in same_scope if value_key(r["attribute"], r["value"]) != new_key]

    # Rule 5: unverified sources can confirm but never overturn
    if source_trust == "unverified":
        if same_value_rows:
            return Decision("MODIFY", "reinforce", same_value_rows[0]["id"],
                            f"An unverified source repeats what memory already holds "
                            f"({_describe(same_value_rows[0])}). It is added as extra evidence only.")
        if different_rows:
            return Decision("REJECT", "low_credibility", different_rows[0]["id"],
                            f"An unverified source says {what}, which contradicts "
                            f"{_describe(different_rows[0])}. Unverified sources cannot overturn "
                            "existing memory, so the claim is rejected and memory is unchanged.")
        return Decision("REVIEW", "unverified_new", None,
                        f"An unverified source says {what} and there is nothing to check it against. "
                        "A human should confirm it before it is trusted.")

    # Rule 6: the writer is not sure
    if claim.claim_type == "uncertain":
        target = different_rows[0]["id"] if different_rows else None
        compare = f" Current memory: {_describe(different_rows[0])}." if different_rows else ""
        return Decision("REVIEW", "uncertain", target,
                        f"The writer is not sure about {what}.{signal_note}{compare} "
                        "Uncertain statements are never applied automatically.")

    # Rule 7: context does not line up
    if not same_scope and other_scopes:
        other_scope_names = sorted({r["scope"] for r in other_scopes})
        if claim.scope == "general":
            return Decision("REVIEW", "scope_unclear", other_scopes[0]["id"],
                            f"The claim does not say which environment it applies to, but memory "
                            f"holds separate values for: {', '.join(other_scope_names)}. "
                            "A human must say which one it means.")
        if "general" in other_scope_names:
            return Decision("REVIEW", "scope_unclear", other_scopes[0]["id"],
                            f"Memory holds a value with no environment ({_describe(other_scopes[0])}) "
                            f"and the new claim is specific to '{claim.scope}'. "
                            "A human must say whether they are the same thing.")

    # Rule 8: nothing stored for this exact entity + attribute + scope
    if not same_scope:
        if other_scopes:
            names = ", ".join(sorted({r["scope"] for r in other_scopes}))
            return Decision("COEXIST", "different_scope", other_scopes[0]["id"],
                            f"Memory already holds this attribute for other environments ({names}). "
                            f"'{claim.scope}' is a different context, so both values are valid "
                            "at the same time.")
        if other_entities_have_attribute:
            return Decision("COEXIST", "different_entity", None,
                            f"This is the first {attribute_label(claim.attribute)} stored for "
                            f"{claim.entity}. Other entities have their own values, which are "
                            "separate facts and do not conflict.")
        return Decision("COEXIST", "new_fact", None,
                        f"Nothing is stored yet for {claim.entity} · "
                        f"{attribute_label(claim.attribute)} · {claim.scope}. Stored as a new fact.")

    # Rule 9: something is already stored for the same entity + attribute + scope
    current = max(same_scope, key=lambda r: (r["valid_from"] or "", r["id"]))

    if kind == "multi":
        if same_value_rows:
            return Decision("MODIFY", "reinforce", same_value_rows[0]["id"],
                            f"Same fact as {_describe(same_value_rows[0])}. Added as extra evidence.")
        return Decision("COEXIST", "multi_value", None,
                        f"{attribute_label(claim.attribute)} can hold several values, "
                        f"so '{claim.value}' is added alongside the existing ones.")

    if same_value_rows:
        match = same_value_rows[0]
        if (claim.claim_type == "correction" and not claim.valid_from_approx
                and claim.valid_from != match["valid_from"]):
            # Applying the correction moves the end of EVERY past period that ends where the current
            # one starts (memory.apply_decision). Only one of them can really be the period just before;
            # if several share that boundary, MemoryMesh cannot tell which, so a human must decide.
            boundary = sorted((r for r in history if r["valid_to"] and r["valid_to"] == match["valid_from"]),
                              key=lambda r: (r["valid_from"] or "", r["id"]))
            if len(boundary) > 1:
                periods = "; ".join(f"{_describe(r)}, valid {r['valid_from'] or 'from an unknown date'} "
                                    f"to {r['valid_to']}" for r in boundary)
                return Decision("REVIEW", "conflict", match["id"],
                                f"The text moves the start of {_describe(match)} from {match['valid_from']} to "
                                f"{claim.valid_from}.{signal_note} But {len(boundary)} past periods end on "
                                f"{match['valid_from']}: {periods}. MemoryMesh cannot tell which one came just "
                                "before, so it will not move them automatically; a human must decide.")
            # Any OTHER past period still running on the corrected date would be jumped over and
            # overlapped. Only the period just before (ending where the current one starts) is adjusted.
            jumped = sorted((r for r in history
                             if r["valid_to"] and r["valid_to"] > claim.valid_from
                             and r["valid_to"] != match["valid_from"]),
                            key=lambda r: (r["valid_from"] or "", r["id"]))
            if jumped:
                periods = "; ".join(f"{_describe(r)}, valid {r['valid_from'] or 'from an unknown date'} "
                                    f"to {r['valid_to']}" for r in jumped)
                return Decision("REVIEW", "conflict", match["id"],
                                f"The text moves the start of {_describe(match)} from {match['valid_from']} to "
                                f"{claim.valid_from}.{signal_note} That would jump over past periods that "
                                f"were still running on {claim.valid_from}: {periods}. MemoryMesh will not "
                                "rewrite them automatically, so a human must decide.")
            # The value before it ends where it starts, so it would now end on the corrected date.
            # An EXACT start on or after that date would leave an empty or reversed period: a human
            # must decide. (An estimated start there is cleared to unknown when the correction is applied.)
            cut_short = [r for r in history
                         if r["valid_to"] and r["valid_to"] == match["valid_from"] and r["valid_from"]
                         and not r["valid_from_approx"] and r["valid_from"] >= claim.valid_from]
            if cut_short:
                prev = cut_short[0]
                return Decision("REVIEW", "conflict", match["id"],
                                f"The text moves the start of {_describe(match)} from {match['valid_from']} to "
                                f"{claim.valid_from}.{signal_note} But {_describe(prev)} only started on "
                                f"{prev['valid_from']} (a date written in the text), so it cannot end on "
                                f"{claim.valid_from}. A human must decide.")
            return Decision("MODIFY", "date_correction", match["id"],
                            f"The value matches {_describe(match)}, but the text corrects its start "
                            f"date from {match['valid_from']} to {claim.valid_from}.{signal_note} "
                            "The date is updated and the old date is kept in the history.")
        return Decision("MODIFY", "reinforce", match["id"],
                        f"Same fact as {_describe(match)}. No new memory is created; this source is "
                        "added as extra evidence.")

    # "changed from X to Y": X must be the value memory holds just before the change. Nothing is
    # replaced or split automatically when the text and memory disagree, or when it cannot be checked.
    if claim.previous_value:
        stated = value_key(claim.attribute, claim.previous_value)
        said = f"The text says the value changed from '{claim.previous_value}' to '{claim.value}'"
        if not (claim.valid_from and current["valid_from"] and claim.valid_from < current["valid_from"]):
            # An ordinary update: X must be the current value
            if stated != value_key(current["attribute"], current["value"]):
                return Decision("REVIEW", "conflict", current["id"],
                                f"{said}, but memory holds {_describe(current)}.{signal_note} The stated previous "
                                "value does not match the stored value, so nothing is replaced automatically; "
                                "a human must decide.")
        else:
            # Dated before the current value: X must be the value of the ONE past period that covers that
            # date. A period counts only if its start is known and on or before the date.
            day = claim.valid_from
            covering = [r for r in history
                        if r["valid_to"] and r["valid_from"] and r["valid_from"] <= day < r["valid_to"]]
            if claim.valid_from_approx or len(covering) != 1:
                reason = ("the date is not written in the text" if claim.valid_from_approx else
                          f"memory has no single past period with a known start that covers {day}")
                return Decision("REVIEW", "conflict", current["id"],
                                f"{said} on {day}, which is before {_describe(current)} (from "
                                f"{current['valid_from']}).{signal_note} The value on {day} cannot be safely "
                                f"verified ({reason}), so the stated previous value is not checked and nothing "
                                "is changed automatically; a human must decide.")
            past = covering[0]
            if stated != value_key(past["attribute"], past["value"]):
                return Decision("REVIEW", "conflict", past["id"],
                                f"{said} on {day}, but on that date memory holds {_describe(past)}, valid "
                                f"{past['valid_from']} to {past['valid_to']}.{signal_note} The stated previous "
                                "value does not match, so the history is not changed automatically; "
                                "a human must decide.")

    if is_more_specific(new_key, value_key(current["attribute"], current["value"])):
        return Decision("MODIFY", "refine", current["id"],
                        f"'{claim.value}' is a more specific version of {_describe(current)}. "
                        "The memory is refined and the old value is kept in the history.")

    if claim.claim_type == "correction":
        # A correction with a written date makes the new value true from that date. If a past
        # period is still running on that date, the two would overlap, so a human must decide.
        if claim.valid_from and not claim.valid_from_approx:
            clashing = [r for r in history if r["valid_to"] and r["valid_to"] > claim.valid_from]
            if clashing:
                past = min(clashing, key=lambda r: (r["valid_to"], r["id"]))
                return Decision("REVIEW", "conflict", current["id"],
                                f"The text corrects {_describe(current)} to '{claim.value}' from "
                                f"{claim.valid_from}.{signal_note} But the history says {_describe(past)} "
                                f"was valid from {past['valid_from'] or 'an unknown date'} to "
                                f"{past['valid_to']}, which overlaps that date. MemoryMesh will not "
                                "rewrite the history automatically, so a human must decide.")
        return Decision("REPLACE", "correction", current["id"],
                        f"The text explicitly corrects {_describe(current)}.{signal_note} "
                        "The old value is marked as corrected (it was never true) and the new value "
                        "becomes active. Nothing is deleted.")

    # Claims dated before the current fact. Estimated dates never decide the order.
    # A claim with no date at all (only possible when decide() is called directly) skips
    # every date comparison.
    if claim.valid_from and current["valid_from"] and claim.valid_from < current["valid_from"]:
        if claim.valid_from_approx:
            return Decision("REVIEW", "conflict", current["id"],
                            f"The claim ({what}) has no date in the text, and it was received on "
                            f"{claim.valid_from}, before {_describe(current)} starts on "
                            f"{current['valid_from']}. MemoryMesh cannot tell which came first, so a "
                            "human must decide.")
        # Periods that need an end date; rows replaced by a more specific value have none
        past = [r for r in history if r["valid_to"]]
        if claim.claim_type == "update" and current["valid_from_approx"]:
            blocking = [r for r in past if r["valid_to"] > claim.valid_from]
            if blocking:
                return Decision("REVIEW", "conflict", current["id"],
                                f"The text says the value changed to '{claim.value}' on {claim.valid_from}, "
                                f"but the history says {_describe(blocking[0])} was valid until "
                                f"{blocking[0]['valid_to']}. A human must decide.")
            return Decision("REPLACE", "supersede", current["id"],
                            f"{_describe(current)} is replaced because the text says the value changed on "
                            f"{claim.valid_from}.{signal_note} The current value only had an estimated start "
                            f"({current['valid_from']}, the day it was received), so the written date "
                            f"wins. The old value becomes historical, true until {claim.valid_from}; its "
                            "start is now unknown, and the new value becomes active.")
        return _backdated(claim, new_key, current, past, what, signal_note)

    # A written date after the current start is truly later, even if that start is only
    # an estimate: an estimated start is the day the value was KNOWN, so it began on or before it.
    later_date = (not claim.valid_from_approx and claim.valid_from and current["valid_from"]
                  and claim.valid_from > current["valid_from"])
    if claim.claim_type == "update" or later_date:
        reason = []
        if claim.claim_type == "update":
            reason.append("the text says the value changed")
        if later_date:
            reason.append(f"its date {claim.valid_from} is after {current['valid_from']}")
        return Decision("REPLACE", "supersede", current["id"],
                        f"{_describe(current)} is replaced because {' and '.join(reason)}."
                        f"{signal_note} The old value becomes historical (true until "
                        f"{claim.valid_from}) and the new value becomes active.")

    return Decision("REVIEW", "conflict", current["id"],
                    f"The claim ({what}) contradicts {_describe(current)}, and nothing in the text "
                    "says the value changed or gives a newer date. MemoryMesh will not guess which "
                    "is right, so a human must decide.")
