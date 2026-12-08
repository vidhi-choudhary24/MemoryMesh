"""Answer questions from memory.

1. understand_question(): find the entity, attribute, environment, date and question type
   using simple rules (fast, free and repeatable).
2. The matching SQL query fetches the facts.
3. build_answer() writes the answer from those facts with a fixed template, so the facts
   in the answer always match the database.
4. (Optional) polish_with_ai() asks Gemini for one short, fact-free introduction sentence,
   shown above the template answer. The answer itself is never changed by the AI.

Dependency questions (Stage 4G): a question with dependency wording ('depends on', 'relies on', 'dependents',
'revalidation', 'what would be affected if', 'dependency links') gets one of the question types of
memorymesh.dependency_answers, which answers it from the dependency engine with fixed templates. Any other
question is understood and answered exactly as before.

Every value taken from memory or from the question (names, values, sources, explanations, dates) goes
through an `escape` function before it is put into the template. By default it is left exactly as
stored; the app passes a Markdown escaper so stored text is shown literally while the template's own
formatting (bold values, [M3] citations, lists) is kept.
"""
import re
from dataclasses import dataclass, field
from typing import Optional

from . import db, signals
from .llm import LLMError, call_gemini
from .normalize import ATTRIBUTES, attribute_label, entity_key, is_vague_entity, normalize_scope, value_key

INTENTS = ("current", "as_of", "history", "known_at", "ever", "review")   # dependency_answers.INTENTS: the others
# An environment word, not inside a host name ('db01.prod.example.com' names no environment)
_SCOPE_WORD = re.compile(r"(?<![\w.\-])(production|prod|staging|stage|development|dev|testing|test|qa)(?![\w\-]|\.\w)")


@dataclass
class Query:
    question: str
    entity: Optional[str] = None
    attribute: Optional[str] = None
    scope: Optional[str] = None
    date: Optional[str] = None
    value: Optional[str] = None                           # the ONE value asked about, if exactly one was found
    value_candidates: list = field(default_factory=list)  # every value-like word found in the question
    unknown_entities: list = field(default_factory=list)  # entities the question names that memory does not know
    intent: str = "current"
    # Dependency questions only (empty otherwise): every known subject named, in order, and every environment named
    entities: list = field(default_factory=list)
    scopes: list = field(default_factory=list)


@dataclass
class Answer:
    text: str
    facts: list = field(default_factory=list)   # rows used to answer
    query: Optional[Query] = None
    polished: bool = False


def _name_pattern(name: str) -> str:
    """'Server A' also matches 'server-a', 'Server_A' and 'server  a' (the same rule as entity_key)."""
    words = entity_key(name).split()
    return r"(?<!\w)" + r"[\s_\-]+".join(re.escape(w) for w in words) + r"(?!\w)"


# Entity types that are followed by a name: 'Server Z', 'service 9', 'Project Apollo'.
# 'host' is left out on purpose: 'database host db-01' names a value, not an entity.
_TYPED_NAME = re.compile(r"\b(server|service|project|machine|app)\s+([a-z0-9]\w*)", re.I)
_OPENING_NAME = re.compile(r"\s*(?i:is|are|does|did|has|had|was|were|will|can|could|should)\s+([A-Z][a-z]+)\b")
_POSSESSIVE_NAME = re.compile(r"(?<!\w)([A-Z][a-z]+)['’]s\b")
# A second name in a list: 'Is Alice or Bob vegetarian?', 'Alice, Bob and Carol'
_LISTED_NAME = re.compile(r"(?:\b(?i:and|or|nor)\b|,)\s+([A-Z][a-z]+)\b")
# Capitalised words that are never taken as the name of an unknown entity
_NOT_NAMES = (
    {"python", "memorymesh", "gemini", "ubuntu", "windows", "linux", "macos", "debian", "centos", "redhat",
     "january", "february", "march", "april", "may", "june", "july", "august", "september", "october",
     "november", "december", "monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday",
     "production", "prod", "staging", "stage", "development", "dev", "testing", "test", "qa",
     "server", "service", "project", "machine", "app", "host", "system", "database", "memory",
     "anyone", "anybody", "anything", "someone", "somebody", "something", "everyone", "everything",
     "there", "this", "that", "these", "those", "it", "the", "a", "an", "any", "our", "my", "your", "their",
     "we", "you", "they", "he", "she", "i", "what", "which", "who", "when", "where", "how", "why"}
    | {word for info in ATTRIBUTES.values() for keyword in info["keywords"] for word in keyword.split()})


def _find_entities(conn, question: str):
    """(known entity, unknown names). The known entity is the first stored name in the question
    (longest names first, as before), matched without regard to case, hyphens or underscores; vague
    placeholders such as 'it' are never matched. Every stored name is then removed from the
    question, and what is left is searched, conservatively, for names memory does not know: a typed
    name ('Server Z'), a capitalised name opening the question ('Is Bob…'), a possessive ("Bob's")
    or a name listed after 'and' / 'or' / a comma ('Alice or Bob')."""
    rest = re.sub(r"[\s_\-]+", " ", question)
    known = None
    for name in sorted(db.entity_names(conn), key=len, reverse=True):
        if is_vague_entity(name) or not entity_key(name):
            continue
        pattern = _name_pattern(name)
        if re.search(pattern, rest, re.I):
            known = known or name
            rest = re.sub(pattern, " ", rest, flags=re.I)

    unknown = []

    def add(name):
        if name not in unknown:
            unknown.append(name)

    def typed(match):
        kind, ident = match.group(1), match.group(2)
        # A one-character or numbered identifier is always a name ('Server A', 'Service 9');
        # a capitalised word is one only if it is not an ordinary term ('the server Ubuntu').
        if (len(ident) == 1 or re.search(r"\d", ident)
                or (ident[0].isupper() and ident.lower() not in _NOT_NAMES)):
            add(f"{kind.capitalize()} {ident.upper() if len(ident) == 1 else ident}")
            return " "
        return match.group(0)

    rest = _TYPED_NAME.sub(typed, rest)
    opening = _OPENING_NAME.match(rest)
    for match in (([opening] if opening else []) + list(_POSSESSIVE_NAME.finditer(rest))
                  + list(_LISTED_NAME.finditer(rest))):
        if match.group(1).lower() not in _NOT_NAMES:
            add(match.group(1))
    return known, unknown


def _without_known_names(conn, text: str) -> str:
    """`text` with every stored entity name removed (the same matching as _find_entities), so words
    inside a name are not read as anything else: 'The Test Database Server' names no environment."""
    for name in sorted(db.entity_names(conn), key=len, reverse=True):
        if is_vague_entity(name) or not entity_key(name):
            continue
        text = re.sub(_name_pattern(name), " ", text, flags=re.I)
    return text


def _value_candidates(lowered: str, names) -> list:
    """Value-like words in a question: 3.12, db-99, 10.0.0.5, db01.prod.example.com.

    A candidate contains a digit and is not only digits (so years, days and other plain numbers are
    skipped). Entity names (known or unknown), written dates and ordinals ('1st') are never
    candidates; attribute and environment words contain no digits, so they never are either.
    """
    text = lowered
    for name in names:
        text = re.sub(_name_pattern(name), " ", text)
    text = re.sub(r"\b\d{4}-\d{1,2}-\d{1,2}\b", " ", text)
    found = []
    for token in re.findall(r"[a-z0-9][\w\-.]*[a-z0-9]", text):
        if (re.search(r"\d", token) and not token.isdigit()
                and not re.fullmatch(r"\d+(?:st|nd|rd|th)", token) and token not in found):
            found.append(token)
    return found


def understand_question(conn, question: str) -> Query:
    q = Query(question=question)
    lowered = question.lower()

    q.entity, q.unknown_entities = _find_entities(conn, question)

    for attribute, info in ATTRIBUTES.items():
        if any(word in lowered for word in info["keywords"]):
            q.attribute = attribute
            break

    # Not inside a host name: 'db01.prod.example.com' names no environment (same rule as the extractor),
    # and not inside a stored subject's name: 'The Test Database Server' is not the test environment
    scope = _SCOPE_WORD.search(_without_known_names(conn, lowered))
    q.scope = normalize_scope(scope.group(1)) if scope else None

    dates = signals.parse_dates(question, db.now_iso()[:10])
    q.date = dates[0] if dates else None

    q.value_candidates = _value_candidates(lowered, ([q.entity] if q.entity else []) + q.unknown_entities)
    q.value = q.value_candidates[0] if len(q.value_candidates) == 1 else None

    if re.search(r"\b(review|pending|waiting|unresolved|conflicts?)\b", lowered) and not q.entity:
        q.intent = "review"
    elif re.search(r"\b(know|knew|believe|believed|aware)\b", lowered) and q.date:
        q.intent = "known_at"
    elif re.search(r"\bever\b", lowered):
        q.intent = "ever"
    elif re.search(r"\b(when did|when was|history|timeline|change|changed|previous|before)\b", lowered) and not q.date:
        q.intent = "history"
    elif q.date:
        q.intent = "as_of"
    _dependency_question(conn, q, lowered)
    return q


def _names_in_order(conn, text: str) -> list:
    """[(position, name)]: every stored subject named in `text`, in the order they appear (longest names matched
    first, as in _find_entities, so a name inside a longer one is not counted twice)."""
    found = {}
    for name in sorted(db.entity_names(conn), key=len, reverse=True):
        if is_vague_entity(name) or not entity_key(name):
            continue
        pattern = _name_pattern(name)
        match = re.search(pattern, text, re.I)
        if match:
            found[name] = match.start()
            text = re.sub(pattern, lambda m: " " * len(m.group(0)), text, flags=re.I)
    return sorted((at, name) for name, at in found.items())


def _dependency_question(conn, q: Query, lowered: str) -> None:
    """Stage 4G: a question with dependency wording gets a dependency question type (dependency_answers.classify),
    its subject is the first one it names (the others are kept in q.entities) and q.scopes lists every environment
    it names. Its attribute and environments are read outside stored names ('What depends on The Test Database
    Server?' names no database host and no test environment). A question without dependency wording is left
    exactly as understood above."""
    from .dependency_answers import classify
    text = re.sub(r"[\s_\-]+", " ", lowered)
    named = _names_in_order(conn, text)
    intent = classify(text, [name for _, name in named], named[0][0] if named else None)
    if intent is None:
        return
    outside_names = _without_known_names(conn, lowered)
    q.intent = intent
    q.entities = [name for _, name in named]
    q.entity = q.entities[0] if q.entities else None
    q.attribute = next((attribute for attribute, info in ATTRIBUTES.items()
                        if any(word in outside_names for word in info["keywords"])), None)
    q.scopes = list(dict.fromkeys(normalize_scope(m.group(1)) for m in _SCOPE_WORD.finditer(outside_names)))


def _base_filters(q: Query):
    sql, params = " WHERE 1 = 1", []
    if q.entity:
        sql += " AND e.name = ?"
        params.append(q.entity)
    if q.attribute:
        sql += " AND m.attribute = ?"
        params.append(q.attribute)
    if q.scope:
        sql += " AND m.scope = ?"
        params.append(q.scope)
    return sql, params


def _as_stored(text: str) -> str:
    """The default `escape`: a dynamic value is put into the answer exactly as stored."""
    return text


def _label(row, escape=_as_stored) -> str:
    scope = "" if row["scope"] == "general" else f" ({escape(row['scope'])})"
    return f"{escape(row['entity_name'])}{scope} · {escape(attribute_label(row['attribute']))}"


def _since(row, escape=_as_stored) -> str:
    approx = " (approx.)" if row["valid_from_approx"] else ""
    return f"since {escape(row['valid_from'])}{approx}" if row["valid_from"] else ""


def _period(row, escape=_as_stored) -> str:
    start = escape(row["valid_from"]) if row["valid_from"] else "unknown start"
    end = escape(row["valid_to"]) if row["valid_to"] else "now"
    approx = " (start approx.)" if row["valid_from_approx"] and row["valid_from"] else ""
    if row["valid_from"] and row["valid_to"] == row["valid_from"]:
        # Periods are [valid_from, valid_to): equal dates mean the value was replaced the day it began
        return f"{start} (replaced the same day){approx}"
    return f"{start} → {end}{approx}"


def build_answer(conn, q: Query, escape=_as_stored) -> Answer:
    """The answer to a question, written from the stored facts with a fixed template. `escape` is
    applied to every value that comes from memory or from the question, and to nothing else."""
    e = escape
    # A named entity memory does not know: never fall back to other entities, for any question type.
    # A question that mixes a known and an unknown entity is refused too, rather than half-answered.
    if q.unknown_entities:
        names = " and ".join(e(n) for n in q.unknown_entities)
        if q.intent == "ever" and not q.entity:
            return Answer(f"No. Nothing about {names} has been recorded.", [], q)
        text = f"I have no memory about {names}. I won't guess."
        if q.entity:
            text += f" Ask about {e(q.entity)} on its own to see what is recorded for it."
        return Answer(text, [], q)

    if q.intent not in INTENTS:                   # a dependency question (Stage 4G), after the unknown-subject refusal
        from .dependency_answers import answer as dependency_answer
        return dependency_answer(conn, q, escape)

    if q.intent == "review":
        rows = conn.execute(db.MEMORY_SELECT + " WHERE m.status = 'pending_review' ORDER BY m.id").fetchall()
        if not rows:
            return Answer("Nothing is waiting for review.", [], q)
        lines = [f"- {_label(r, e)} = {e(r['value'])} [M{r['id']}], from {e(r['source_name'])}" for r in rows]
        return Answer(f"{len(rows)} item(s) are waiting for human review:\n" + "\n".join(lines), rows, q)

    if not q.entity and not q.attribute:
        return Answer("I could not tell which entity or attribute the question is about. "
                      "Try naming it, e.g. 'What Python version does Server A use?'", [], q)

    where, params = _base_filters(q)

    if q.intent == "current":
        rows = conn.execute(db.MEMORY_SELECT + where + " AND m.status = 'active' ORDER BY m.scope, m.id",
                            params).fetchall()
        pending = conn.execute(db.MEMORY_SELECT + where + " AND m.status = 'pending_review'", params).fetchall()
        if not rows and not pending:
            return Answer("I have no stored memory that answers this. I won't guess.", [], q)
        lines = []
        for r in rows:
            sources = db.memory_sources(conn, r["id"])
            src = (f"{len(sources)} sources: {', '.join(e(s) for s in sources)}" if len(sources) > 1
                   else f"source: {e(sources[0])}")
            lines.append(f"- {_label(r, e)} = **{e(r['value'])}** {_since(r, e)} [M{r['id']}] ({src})")
        text = "Current memory:\n" + "\n".join(lines) if rows else "No confirmed value is stored."
        if pending:
            text += "\n\nUnresolved (waiting for review, not counted as true):\n" + "\n".join(
                f"- {_label(r, e)} = {e(r['value'])} [M{r['id']}], from {e(r['source_name'])}" for r in pending)
        return Answer(text, list(rows) + list(pending), q)

    if q.intent == "as_of":
        # A historical row with no end date was replaced by a more specific value for the same
        # period (MODIFY/refine), so only the refined value counts. Rows whose start is unknown
        # are left out: MemoryMesh cannot say they were true on a given date.
        rows = conn.execute(
            db.MEMORY_SELECT + where +
            " AND (m.status = 'active' OR (m.status = 'historical' AND m.valid_to IS NOT NULL))"
            " AND m.valid_from <= ? AND (m.valid_to IS NULL OR m.valid_to > ?) ORDER BY m.scope",
            params + [q.date, q.date]).fetchall()
        if not rows:
            return Answer(f"I have no memory of what was true on {e(q.date)}.", [], q)
        lines = [f"- {_label(r, e)} = **{e(r['value'])}** [M{r['id']}] (valid {_period(r, e)})" for r in rows]
        return Answer(f"On {e(q.date)}:\n" + "\n".join(lines), rows, q)

    if q.intent == "known_at":
        moment = q.date + "T23:59:59"
        # Only values MemoryMesh treated as current at that moment:
        # - a row stored directly as a past period (backdated fact or period split) was never
        #   believed current: it is historical but nothing ever superseded it;
        # - a claim accepted from review was only believed from the moment it was accepted,
        #   not from the day the text was received (it was waiting for review until then).
        believed_from = ("COALESCE((SELECT MIN(h.changed_at) FROM memory_history h WHERE h.memory_id = m.id"
                         " AND h.change IN ('review_accept_new', 'review_keep_both')), m.recorded_at)")
        rows = conn.execute(
            db.MEMORY_SELECT + where +
            " AND m.status IN ('active', 'historical', 'corrected')"
            " AND NOT (m.status = 'historical' AND m.superseded_at IS NULL)"
            f" AND {believed_from} <= ?"
            " AND (m.superseded_at IS NULL OR m.superseded_at > ?) ORDER BY m.scope",
            params + [moment, moment]).fetchall()
        if not rows:
            return Answer(f"On {e(q.date)}, MemoryMesh had not recorded anything about this yet.", [], q)
        lines = [f"- {_label(r, e)} = **{e(r['value'])}** [M{r['id']}] (learned {e(r['recorded_at'][:10])} "
                 f"from {e(r['source_name'])})" for r in rows]
        return Answer(f"What MemoryMesh believed at the end of {e(q.date)}:\n" + "\n".join(lines) +
                      "\n\n(Limitation: this replays values and statuses; later date corrections "
                      "are shown with their corrected dates.)", rows, q)

    if q.intent == "ever":
        rows = conn.execute(db.MEMORY_SELECT + where + " ORDER BY m.id", params).fetchall()
        if not q.value:
            # No single value was asked about: list what is recorded, without claiming Yes or No
            accepted = [r for r in rows if r["status"] in ("active", "historical")]
            if q.value_candidates:
                lead = (f"I could not tell which single value you are asking about "
                        f"({', '.join(e(v) for v in q.value_candidates)}).")
            else:
                lead = "I could not tell which value you are asking about."
            if not accepted:
                return Answer(f"{lead} Nothing accepted is recorded for this.", [], q)
            lines = [f"- {_label(r, e)} = {e(r['value'])} [M{r['id']}] (valid {_period(r, e)}, {r['status']})"
                     for r in accepted]
            return Answer(f"{lead} Recorded values:\n" + "\n".join(lines), accepted, q)
        # Same normalisation on both sides: 'DB-01' matches 'db-01', 'Python 3.12' matches '3.12'
        rows = [r for r in rows if value_key(r["attribute"], r["value"]) == value_key(r["attribute"], q.value)]
        if not rows:
            return Answer("No. Nothing like that has ever been recorded.", [], q)
        true_rows = [r for r in rows if r["status"] in ("active", "historical")]
        if true_rows:
            lines = [f"- {_label(r, e)} = {e(r['value'])} [M{r['id']}] (valid {_period(r, e)}, {r['status']})"
                     for r in true_rows]
            return Answer("Yes:\n" + "\n".join(lines), true_rows, q)
        lines = []
        for r in rows:
            reason = conn.execute("SELECT explanation FROM decisions WHERE memory_id = ? ORDER BY id DESC LIMIT 1",
                                  (r["id"],)).fetchone()
            state = ("is waiting for review (not counted as true)" if r["status"] == "pending_review"
                     else f"was {r['status'].replace('_', ' ')}")
            lines.append(f"- [M{r['id']}] {e(r['value'])} from {e(r['source_name'])} {state}: "
                         f"{e(reason['explanation']) if reason else ''}")
        return Answer("No. Memory has never accepted this. Claims that were received:\n" + "\n".join(lines), rows, q)

    # history
    rows = conn.execute(db.MEMORY_SELECT + where +
                        " AND m.status IN ('active', 'historical', 'corrected') ORDER BY m.scope, m.valid_from, m.id",
                        params).fetchall()
    if not rows:
        return Answer("I have no history for this.", [], q)
    lines = []
    for r in rows:
        lines.append(f"- {_label(r, e)} = **{e(r['value'])}** [M{r['id']}] valid {_period(r, e)} — {r['status']}")
        for h in conn.execute("SELECT * FROM memory_history WHERE memory_id = ? AND change = 'date_corrected' "
                              "AND field = 'valid_from'", (r["id"],)):
            lines.append(f"    - start date corrected from {e(h['old_value'])} to {e(h['new_value'])} "
                         f"(on {e(h['changed_at'][:10])})")
    return Answer("History:\n" + "\n".join(lines), rows, q)


POLISH_PROMPT = """Write ONE short, friendly sentence that introduces an answer to the QUESTION.
Do not answer the question. Do not mention any value, version, host, date, number, yes or no.
Example: "Here is what memory has recorded about this."

QUESTION: {question}
"""

INTRO_MAX_LENGTH = 160
# Words that could state, pre-empt or change the meaning of the answer shown below the introduction
_INTRO_BANNED_WORDS = re.compile(
    r"\b(yes|no|not|never|neither|nor|none|nothing|nobody|cannot|false|true|rejected|accepted|active|"
    r"historical|until|since|current|currently|previously|formerly|confirmed|correct|incorrect|wrong|"
    r"pending|january|february|march|april|may|june|july|august|september|october|november|december|"
    r"today|yesterday|tomorrow)\b|n['’]t\b", re.I)


def _valid_intro(intro, answer: Answer) -> Optional[str]:
    """The introduction, trimmed, if it is safe to show above the answer; otherwise None.
    It must say nothing factual: no digits, citations, dates, identifiers, values or verdicts."""
    if not isinstance(intro, str):
        return None
    intro = intro.strip()
    if not intro or "\n" in intro or "\r" in intro or len(intro) > INTRO_MAX_LENGTH:
        return None
    if re.search(r"\d", intro) or re.search(r"[\[\]]", intro):        # numbers, dates, versions, [M1]
        return None
    if re.search(r"[.!?;:]", intro[:-1]):                              # a second sentence, or a list
        return None
    if re.search(r"\w[-_./@:\\]\w", intro):                            # identifiers: db-primary, example.com
        return None
    if _INTRO_BANNED_WORDS.search(intro):
        return None
    lowered = intro.lower()
    for row in answer.facts:                                           # any value from the answer itself
        value = str(row["value"]).strip().lower()
        if value and re.search(r"(?<!\w)" + re.escape(value) + r"(?!\w)", lowered):
            return None
    return intro


def polish_with_ai(conn, answer: Answer, escape=_as_stored) -> Answer:
    """Optional: put one AI-written introduction sentence above the answer.

    The answer itself is never changed: the result is the introduction, a blank line, then the
    original text byte for byte. Answers without citations are never sent to the AI. Anything
    unusable (an AI error, a non-text or empty reply, or an introduction that fails the checks)
    leaves the original answer as it is. Cached replies go through the same checks every time.
    The introduction is AI-written text, so it goes through `escape` like any other dynamic value.
    """
    if not re.search(r"\[M\d+\]", answer.text):
        return answer
    try:
        intro = call_gemini(POLISH_PROMPT.format(question=answer.query.question), conn=conn, as_json=False)
    except (LLMError, AttributeError, TypeError):                       # AI down, or a malformed reply
        return answer
    intro = _valid_intro(intro, answer)
    if intro is None:
        return answer
    return Answer(f"{escape(intro)}\n\n{answer.text}", answer.facts, answer.query, polished=True)


def ask(conn, question: str, use_ai: bool = False, escape=_as_stored) -> Answer:
    """Answer a question from memory. `escape` is applied to every dynamic value in the answer (see
    build_answer); the app passes a Markdown escaper, other callers get the values as stored."""
    answer = build_answer(conn, understand_question(conn, question), escape)
    return polish_with_ai(conn, answer, escape) if use_ai else answer
