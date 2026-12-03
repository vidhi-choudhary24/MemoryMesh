"""Small data containers used across the project."""
from dataclasses import dataclass, field
from typing import Optional

TRUST_LEVELS = ("verified", "normal", "unverified")
CLAIM_TYPES = ("statement", "update", "correction", "uncertain", "event")
DECISIONS = ("REPLACE", "MODIFY", "COEXIST", "REJECT", "REVIEW")


@dataclass
class Claim:
    """One fact pulled out of a sentence, e.g. Server A / python_version / 3.12 / production."""
    entity: str
    attribute: str
    value: str
    scope: str = "general"
    valid_from: Optional[str] = None      # 'YYYY-MM-DD'
    valid_from_approx: bool = True        # True = date was not written in the text
    claim_type: str = "statement"         # statement | update | correction | uncertain | event
    injection: bool = False               # text tried to give the system instructions
    negated: bool = False                 # text says the value is NOT true
    signals: list = field(default_factory=list)  # human-readable notes on what was detected
    previous_value: Optional[str] = None  # "changed FROM db-01 to db-03": the value the text says it replaced


@dataclass
class Decision:
    """What the decision engine decided for one claim."""
    decision: str                 # REPLACE | MODIFY | COEXIST | REJECT | REVIEW
    sub_type: str                 # e.g. supersede, reinforce, different_scope
    target_id: Optional[int]      # the existing memory this decision acts on (if any)
    explanation: str              # plain-English reason shown in the app
    valid_to: Optional[str] = None  # end date the engine worked out for a backdated (historical) claim
