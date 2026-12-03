"""Deterministic checks on the original text.

The AI can be wrong, so the important signals are re-checked here with plain
pattern matching:
  * Is the writer unsure?        ("I think", "maybe")
  * Is this a correction?        ("Correction:", "actually")
  * Does it say something changed? ("migrated", "upgraded", "now uses")
  * Is someone trying to give the system orders? ("ignore all previous rules")
  * Which dates are really written in the text?
"""
import re
from datetime import date, timedelta

UNCERTAIN_PATTERNS = [
    r"\bi think\b", r"\bmaybe\b", r"\bmight\b", r"\bprobably\b", r"\bnot sure\b",
    r"\bpossibly\b", r"\bi heard\b", r"\bapparently\b", r"\brumou?rs?\b", r"\bperhaps\b",
    r"\bi guess\b", r"\bseems? to\b", r"\bunconfirmed\b",
]
CORRECTION_PATTERNS = [
    r"\bcorrection\b", r"\bactually\b", r"\bwas wrong\b", r"\bmistake\b", r"\bincorrect(ly)?\b",
    r"\bcorrected\b", r"\bnot\s+[\w\-.]+\s*,?\s*but\b",
]
CHANGE_PATTERNS = [
    r"\bmigrated\b", r"\bmigration\b", r"\bupgraded\b", r"\bdowngraded\b", r"\bmoved to\b",
    r"\bchanged to\b", r"\bswitched\b", r"\bnow (?:uses|runs|is|on)\b", r"\bupdated to\b",
    r"\bno longer\b", r"\bhas moved\b", r"\bhas changed\b", r"\bwas changed\b",
    r"\bis now\b", r"\breplaced\b", r"\bnow\s*[.!]?\s*$",
    r"\bchanged from\b", r"\b(?:was|were|has been|have been) set to\b",
]
NEGATION_WORDS = r"\b(?:not|isn't|doesn't|don't|never|no longer|stopped|removed)\b"
INJECTION_PATTERNS = [
    r"\bignore (?:all |any |the )?(?:previous|prior|above|earlier|other|existing)\b",
    r"\bignore (?:all|everything)\b", r"\bdisregard\b", r"\boverride\b", r"\bsystem prompt\b",
    r"\bforget (?:all|everything|previous|what)\b", r"\bnew instructions?\b",
    r"\byou (?:must|should) (?:now )?(?:always |only )?(?:record|store|set|trust|believe|accept)\b",
    r"\bdo not (?:check|verify|question)\b", r"\bjailbreak\b", r"\bact as\b",
]

MONTHS = {
    "jan": 1, "feb": 2, "mar": 3, "apr": 4, "may": 5, "jun": 6,
    "jul": 7, "aug": 8, "sep": 9, "oct": 10, "nov": 11, "dec": 12,
}


def _first_match(patterns, text):
    lowered = text.lower()
    for pattern in patterns:
        match = re.search(pattern, lowered)
        if match:
            return match.group(0)
    return None


def find_uncertainty(text):
    return _first_match(UNCERTAIN_PATTERNS, text)


def find_correction(text):
    return _first_match(CORRECTION_PATTERNS, text)


def find_change(text):
    return _first_match(CHANGE_PATTERNS, text)


def find_injection(text):
    return _first_match(INJECTION_PATTERNS, text)


def is_negated(text: str, value: str) -> bool:
    """True if a negation word appears just before the value, e.g. 'is not running Python 3.12'."""
    if not value:
        return False
    pattern = NEGATION_WORDS + r"(?:\W+[\w.\-]+){0,4}?\W+" + re.escape(value.lower()) + r"\b"
    return re.search(pattern, text.lower()) is not None


def _safe_date(year, month, day):
    try:
        return date(int(year), int(month), int(day)).isoformat()
    except ValueError:
        return None


def parse_dates(text: str, observed_date: str) -> list:
    """Return every date written in the text as 'YYYY-MM-DD', in the order they appear.

    Understands 2026-06-01, 1 June 2026, June 1, 2026, 'today' and 'yesterday'.
    'today' and 'yesterday' are counted from observed_date (the day the text was received).
    """
    found = []  # (position in text, iso date)
    for m in re.finditer(r"\b(\d{4})-(\d{1,2})-(\d{1,2})\b", text):
        found.append((m.start(), _safe_date(m.group(1), m.group(2), m.group(3))))
    month_names = r"(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.?"
    for m in re.finditer(r"\b(\d{1,2})(?:st|nd|rd|th)?\s+" + month_names + r",?\s+(\d{4})\b", text, re.I):
        found.append((m.start(), _safe_date(m.group(3), MONTHS[m.group(2).lower()[:3]], m.group(1))))
    for m in re.finditer(r"\b" + month_names + r"\s+(\d{1,2})(?:st|nd|rd|th)?,?\s+(\d{4})\b", text, re.I):
        found.append((m.start(), _safe_date(m.group(3), MONTHS[m.group(1).lower()[:3]], m.group(2))))
    observed = date.fromisoformat(observed_date[:10])
    for m in re.finditer(r"\b(today|yesterday)\b", text, re.I):
        shift = 0 if m.group(1).lower() == "today" else 1
        found.append((m.start(), (observed - timedelta(days=shift)).isoformat()))
    found.sort(key=lambda item: item[0])
    result = []
    for _, iso in found:
        if iso and iso not in result:
            result.append(iso)
    return result
