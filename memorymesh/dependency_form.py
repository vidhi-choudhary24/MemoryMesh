"""A dependency entered in a structured form, checked before it is previewed. Reads only.

    check(conn, "Inventory Application", "The Test Database Server", "depends_on_python_version",
          "production", "Its ORM pins the Python version.")

returns a DependencyCheck. When it has no errors, `claim` is one genuine structured dependency claim
(normalize.DEPENDENCY_ATTRIBUTES), and `text` is the observation it is recorded with: a plain sentence
describing the link, followed by the person's explanation if they gave one. `signal_text` is the
explanation alone ('' when there is none). Pass all three to
preview.preview(conn, check.text, ..., claims=[check.claim], signal_text=check.signal_text); commit()
then saves exactly that claim through the normal ingest(), finalize_claim() and decision engine, recorded
as 'structured'. Signals (uncertainty, negation, correction, change) are read from the explanation only,
so words inside a subject's name ('I think App') never change how the dependency is classified.

The upstream must be a subject memory already knows, and the claim uses its exact stored name, so the
dependency engine always recognises the link. Notes are information for the person, never errors: for
example, a dependency is never flagged for revalidation itself, so a dependent subject with no other facts
has nothing that can be flagged (the existing rule in dependency_impact).
"""
import re
import unicodedata
from dataclasses import dataclass, field
from typing import Optional

from .dependency_impact import _compatible, _flaggable
from .memory import MAX_NOTE_CHARS, note_length_error
from .normalize import (DEPENDENCY_ATTRIBUTES, attribute_label, entity_key, is_vague_entity, normalize_scope,
                        upstream_attribute, value_key)

# The environments a dependency can be limited to ('general' = every environment)
SCOPES = ("general", "production", "staging", "development", "test")
MAX_NAME_CHARS = 120                      # a subject name is a name, not a sentence


@dataclass
class DependencyCheck:
    claim: Optional[dict] = None          # the structured claim, when there are no errors
    text: str = ""                        # the observation text it is recorded with
    signal_text: str = ""                 # the explanation alone: the words read for signals
    errors: list = field(default_factory=list)
    notes: list = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.errors


def _text(value) -> str:
    return value.strip() if isinstance(value, str) else ""


def _name_problem(name: str, role: str) -> str:
    """Why `name` (already trimmed) cannot be a subject name, or '' when it can."""
    if len(name) > MAX_NAME_CHARS:
        return (f"The {role} name is {len(name):,} characters long; a subject name can be at most "
                f"{MAX_NAME_CHARS} characters.")
    if any(unicodedata.category(ch).startswith("C") for ch in name):
        return (f"The {role} name contains a line break, tab or other control character. "
                "Write it on one line, as plain text.")
    return ""


def _stored_entity(conn, name: str):
    """The stored subject whose key matches `name` ('server-a' finds 'Server A'), or None."""
    key = entity_key(name)
    if not key:
        return None
    return conn.execute("SELECT id, key, name FROM entities WHERE key = ?", (key,)).fetchone()


def sentence(dependent: str, upstream: str, attribute: str, scope: str) -> str:
    """'Inventory Application depends on The Test Database Server's Python version (production).'"""
    where = "" if scope == "general" else f" ({scope})"
    return f"{dependent} depends on {upstream}'s {attribute_label(upstream_attribute(attribute))}{where}."


def check(conn, dependent, upstream, attribute, scope="general", explanation="") -> DependencyCheck:
    result = DependencyCheck()
    dependent_name, upstream_name = _text(dependent), _text(upstream).strip(" .")   # the engine's rule

    # The explanation: optional text. None or blank = none; anything that is not text is refused.
    if explanation is None:
        explanation = ""
    elif isinstance(explanation, str):
        explanation = explanation.strip()
    else:
        result.errors.append(f"The explanation must be text, not {type(explanation).__name__}. "
                             "Leave it empty if there is nothing to add.")
        explanation = ""

    # The dependent subject: a clear name (it may be new); an existing subject keeps its stored name
    dependent_row = None
    if not dependent_name:
        result.errors.append("Name the subject that depends on something.")
    elif _name_problem(dependent_name, "dependent subject's"):
        result.errors.append(_name_problem(dependent_name, "dependent subject's"))
        dependent_name = ""
    elif (is_vague_entity(dependent_name) or not entity_key(dependent_name)
          or not re.search(r"[^\W_]", dependent_name)):            # at least one letter or digit
        result.errors.append(f"'{dependent_name}' does not clearly name a subject. Use its name, "
                             "for example 'Inventory Application'.")
    else:
        dependent_row = _stored_entity(conn, dependent_name)
        if dependent_row:
            dependent_name = dependent_row["name"]

    # The upstream subject: must already be in memory, and is used under its exact stored name
    upstream_row = None
    if not upstream_name:
        result.errors.append("Choose the subject it depends on.")
    elif _name_problem(upstream_name, "upstream subject's"):
        result.errors.append(_name_problem(upstream_name, "upstream subject's"))
        upstream_name = ""
    else:
        upstream_row = _stored_entity(conn, upstream_name)
        if upstream_row is None or is_vague_entity(upstream_row["name"]):
            result.errors.append(f"'{upstream_name}' is not a subject MemoryMesh knows. Add a fact about it "
                                 "first, then link to it.")
            upstream_row = None
        else:
            upstream_name = upstream_row["name"]

    if dependent_name and upstream_name and entity_key(dependent_name) == entity_key(upstream_name):
        result.errors.append(f"{dependent_name} cannot depend on itself. Choose two different subjects.")

    if not isinstance(attribute, str) or attribute not in DEPENDENCY_ATTRIBUTES:
        supported = ", ".join(attribute_label(upstream_attribute(a)) for a in DEPENDENCY_ATTRIBUTES)
        result.errors.append(f"Unsupported dependency type {attribute!r}. Supported: {supported}.")
        attribute = None

    scope_name = normalize_scope(scope) if isinstance(scope, str) or scope is None else None
    if scope_name not in SCOPES:
        result.errors.append(f"Unsupported environment {scope!r}. Choose one of: {', '.join(SCOPES)}.")
        scope_name = None

    if result.errors:
        return result

    described = sentence(dependent_name, upstream_name, attribute, scope_name)
    text = f"{described} {explanation}" if explanation else described
    if note_length_error(text):
        result.errors.append(_length_error(described, explanation))
        return result

    result.text, result.signal_text = text, explanation
    result.claim = {"entity": dependent_name, "attribute": attribute, "value": upstream_name,
                    "scope": scope_name, "valid_from": None, "claim_type": "statement"}
    result.notes = _notes(conn, dependent_row, upstream_row, dependent_name, upstream_name, attribute,
                          scope_name)
    return result


def _length_error(described: str, explanation: str) -> str:
    """Says what actually made the text too long: the explanation itself, or the explanation together
    with the description of the link generated from the subject names."""
    if len(explanation) > MAX_NOTE_CHARS:
        return (f"The explanation is too long: {len(explanation):,} characters; the limit is "
                f"{MAX_NOTE_CHARS:,}. Shorten it.")
    if not explanation:
        return (f"The description generated from the subject names is too long ({len(described):,} "
                f"characters; the limit is {MAX_NOTE_CHARS:,}). Use shorter subject names.")
    room = MAX_NOTE_CHARS - len(described) - 1
    return (f"The explanation is {len(explanation):,} characters, but with these subject names it can be at "
            f"most {room:,}: the description of the link generated from the names takes {len(described):,} of "
            f"the {MAX_NOTE_CHARS:,} characters allowed. Shorten the explanation.")


def _notes(conn, dependent_row, upstream_row, dependent_name, upstream_name, attribute, scope) -> list:
    notes = []
    watched = upstream_attribute(attribute)
    label = attribute_label(watched)
    upstream_key = entity_key(upstream_name)

    if dependent_row is not None:
        same = conn.execute("SELECT id, value FROM memories WHERE entity_id = ? AND attribute = ? AND scope = ? "
                            "AND status = 'active' ORDER BY id", (dependent_row["id"], attribute, scope)).fetchall()
        existing = [r["id"] for r in same if value_key(attribute, r["value"]) == upstream_key]
        if existing:
            notes.append(f"This dependency is already recorded [M{existing[0]}]. Saving it again adds this "
                         "entry as extra evidence; it does not create a second dependency.")

    reverse = conn.execute("SELECT id, value FROM memories WHERE entity_id = ? AND attribute = ? "
                           "AND status = 'active' ORDER BY id", (upstream_row["id"], attribute)).fetchall()
    loops = [r["id"] for r in reverse if value_key(attribute, r["value"]) == entity_key(dependent_name)]
    if loops:
        notes.append(f"{upstream_name} already depends on {dependent_name} for its {label} [M{loops[0]}], so "
                     "the two would depend on each other. This is allowed; a change is followed only once.")

    current = [r for r in conn.execute("SELECT scope FROM memories WHERE entity_id = ? AND attribute = ? "
                                       "AND status = 'active'", (upstream_row["id"], watched))
               if _compatible(r["scope"], scope)]
    if not current:
        where = "" if scope == "general" else f" in {scope}"
        notes.append(f"{upstream_name} has no current {label}{where} yet, so there is no value to watch until "
                     "one is recorded. The link will point at the subject itself.")

    flaggable = [] if dependent_row is None else [r for r in _flaggable(conn, dependent_row["id"])
                                                   if _compatible(r["scope"], scope)]
    if not flaggable:
        notes.append(f"{dependent_name} has no other current facts{'' if scope == 'general' else ' in ' + scope}, "
                     f"so nothing can be marked for revalidation yet. The dependency itself is never marked: "
                     f"add {dependent_name}'s own facts (for example its {label}) to have them checked when "
                     f"{upstream_name}'s {label} changes.")
    return notes
