"""Turn messy names into consistent ones so the same fact always matches itself.

'Server-A', 'server a' and 'SERVER A' all become the entity key 'server a'.
'prod', 'production' and 'live' all become the scope 'production'.
"""
import re

# The attributes MemoryMesh knows about.
#   kind = single     -> one value per entity and scope (a new different value is a conflict)
#   kind = multi      -> many values can be true at once (a new value is simply added)
#   kind = preference -> long-term preference; one-off events never change it
#   kind = event      -> something that happened once
ATTRIBUTES = {
    "python_version": {"label": "Python version", "kind": "single", "keywords": ["python"]},
    # Only the full names: a bare "node" is also an ordinary word ("node 3 of the cluster")
    "nodejs_version": {"label": "Node.js version", "kind": "single", "keywords": ["node.js", "nodejs"]},
    "database_host": {"label": "Database host", "kind": "single",
                      "keywords": ["database host", "db host", "database server", "database"]},
    "os_version": {"label": "Operating system", "kind": "single",
                   "keywords": ["operating system", "os version", "ubuntu", "windows server"]},
    "owner": {"label": "Owner", "kind": "single", "keywords": ["owner", "owns", "owned by", "responsible"]},
    "deadline": {"label": "Deadline", "kind": "single", "keywords": ["deadline", "due"]},
    "location": {"label": "Location", "kind": "single", "keywords": ["location", "located", "based in", "lives in"]},
    "diet": {"label": "Diet", "kind": "preference",
             "keywords": ["diet", "vegetarian", "vegan", "pescatarian", "eat meat"]},
    "uses_library": {"label": "Uses library", "kind": "multi", "keywords": ["library", "libraries", "package"]},
    "event": {"label": "Event", "kind": "event", "keywords": []},
}

# Other names the AI might use for the same attribute
ATTRIBUTE_SYNONYMS = {
    "python": "python_version",
    "python_ver": "python_version",
    # No generic names such as "runtime_version": Node.js 22 must never become a Python version
    "node": "nodejs_version",
    "nodejs": "nodejs_version",
    "node_js": "nodejs_version",
    "node_version": "nodejs_version",
    "node_js_version": "nodejs_version",
    "db_host": "database_host",
    "database": "database_host",
    "database_server": "database_host",
    "operating_system": "os_version",
    "os": "os_version",
    "dietary_preference": "diet",
    "diet_preference": "diet",
    "due_date": "deadline",
    "project_deadline": "deadline",
    "library": "uses_library",
    "libraries": "uses_library",
}

SCOPE_SYNONYMS = {
    "prod": "production", "production": "production", "live": "production", "prd": "production",
    "staging": "staging", "stage": "staging", "stg": "staging", "pre-production": "staging",
    "dev": "development", "development": "development",
    "test": "test", "testing": "test", "qa": "test",
    "": "general", "none": "general", "null": "general", "general": "general",
    "default": "general", "all": "general",
}

# Words that do not name a specific entity. A claim about "it" cannot be stored safely.
VAGUE_ENTITIES = {
    "", "it", "this", "that", "they", "them", "he", "she", "someone", "something",
    "the server", "server", "this server", "that server", "the system", "the project",
    "unknown", "none", "null",
}


def entity_key(name: str) -> str:
    """'Server-A ' -> 'server a'"""
    return re.sub(r"[\s_\-]+", " ", (name or "").strip().lower()).strip()


def is_vague_entity(name: str) -> bool:
    return entity_key(name) in VAGUE_ENTITIES


def normalize_attribute(name: str) -> str:
    """'Python Version' -> 'python_version'"""
    snake = re.sub(r"[^a-z0-9]+", "_", (name or "").strip().lower()).strip("_")
    return ATTRIBUTE_SYNONYMS.get(snake, snake)


# Dependencies: "App Nimbus depends on Server Orion for its Python version" is stored as an ordinary memory,
#   entity = App Nimbus, attribute = depends_on_python_version, value = Server Orion (the upstream entity).
# An entity can depend on several upstream entities at once, so these attributes are multi-valued.
# They are kept out of ATTRIBUTES on purpose: ATTRIBUTES drives the AI extraction prompt and the words
# retrieval recognises in questions, and dependencies are not extracted from free text (only stored from
# structured claims). The decision engine sees them through attribute_kind / attribute_label / value_key.
DEPENDENCY_ATTRIBUTES = {
    "depends_on_python_version": {"label": "Depends on (Python version)", "kind": "multi",
                                  "upstream_attribute": "python_version"},
    "depends_on_nodejs_version": {"label": "Depends on (Node.js version)", "kind": "multi",
                                  "upstream_attribute": "nodejs_version"},
    "depends_on_database_host": {"label": "Depends on (database host)", "kind": "multi",
                                 "upstream_attribute": "database_host"},
    "depends_on_os_version": {"label": "Depends on (operating system)", "kind": "multi",
                              "upstream_attribute": "os_version"},
}


def is_dependency_attribute(attribute: str) -> bool:
    return attribute in DEPENDENCY_ATTRIBUTES


def upstream_attribute(attribute: str):
    """'depends_on_python_version' -> 'python_version': the upstream attribute a dependency watches.
    None for any attribute that is not a dependency."""
    return DEPENDENCY_ATTRIBUTES.get(attribute, {}).get("upstream_attribute")


def _attribute_info(attribute: str) -> dict:
    return ATTRIBUTES.get(attribute) or DEPENDENCY_ATTRIBUTES.get(attribute) or {}


def attribute_kind(attribute: str) -> str:
    # Unknown attributes are treated as single-valued: the safest choice,
    # because a different value then goes to REVIEW instead of being added silently.
    return _attribute_info(attribute).get("kind", "single")


def attribute_label(attribute: str) -> str:
    return _attribute_info(attribute).get("label", attribute.replace("_", " ").capitalize())


def normalize_scope(scope) -> str:
    key = (scope or "").strip().lower()
    key = re.sub(r"\s+(environment|env|server|servers)$", "", key)
    return SCOPE_SYNONYMS.get(key, key or "general")


DATE_VALUED = {"deadline"}


def value_key(attribute: str, value: str) -> str:
    """The comparable form of a value: 'Python 3.12' -> '3.12', 'Node.js v22' -> '22', 'DB-01.' -> 'db-01'."""
    text = str(value or "").strip()
    if attribute in DATE_VALUED:
        from .signals import parse_dates   # local import avoids a circular import
        dates = parse_dates(text, "2000-01-01")
        if dates:
            return dates[0]
    if attribute in DEPENDENCY_ATTRIBUTES:          # the value names an entity: 'Server-Orion' = 'server orion'
        return entity_key(text.strip(" ."))
    if attribute in ("python_version", "nodejs_version", "os_version"):
        match = re.search(r"\d+(?:\.\d+)*", text)
        if match:
            return match.group(0)
    return text.strip(" .").lower()


def is_more_specific(new_value: str, old_value: str) -> bool:
    """'3.12.4' is a more specific version of '3.12'."""
    return new_value != old_value and new_value.startswith(old_value + ".")
