"""Which database each workspace uses, and the checks that keep the databases apart.

Two workspaces, three databases:

    Standard memory          My memory             config.DB_PATH              (MEMORYMESH_DB)
                             Demo sandbox          config.DEMO_DB_PATH         (MEMORYMESH_DEMO_DB)
    Dependency intelligence  Dependency workspace  config.DEPENDENCY_DB_PATH   (MEMORYMESH_DEPENDENCY_DB)

The paths are read from config on every call, so tests that point config at temporary files are respected.

Checks (problems(store) lists what is wrong; checked_path(store) refuses with WorkspaceConfigError):
  * My memory and Demo sandbox must be different files. Otherwise both are refused: resetting the
    sandbox would wipe your memory.
  * The Dependency workspace must be a different file from My memory and Demo sandbox, from the four
    files that are protected by name (data/memorymesh.db, data/memorymesh_demo.db, data/dependency_demo.db,
    data/dependency_demo_sandbox.db) and from any file scripts/dependency_demo.py created (they carry its
    mark). Otherwise only the Dependency workspace is refused: a wrong optional setting never blocks the
    Standard workspace.
  * Files are compared by identity when both exist (hard links, \\\\?\\ paths, 8.3 names, share aliases),
    else by normalised path. When identity cannot be established, the store is refused.
Nothing here opens a database: the mark is read from the first 72 bytes of the file, if it exists.
"""
from pathlib import Path

from . import config
from .dependency_scenario import DEMO_FILE_MARK, _same_file, protected_paths

STANDARD, DEPENDENCY = "Standard memory", "Dependency intelligence"
MY_MEMORY, DEMO_SANDBOX, DEPENDENCY_WORKSPACE = "My memory", "Demo sandbox", "Dependency workspace"
WORKSPACES = {STANDARD: (MY_MEMORY, DEMO_SANDBOX), DEPENDENCY: (DEPENDENCY_WORKSPACE,)}
DEFAULT_WORKSPACE = STANDARD

SQLITE_MAGIC = b"SQLite format 3" + bytes(1)


class WorkspaceConfigError(Exception):
    """A workspace's database path is unsafe: it is, or cannot be told apart from, another database."""


def store_paths() -> dict:
    """{store: path} for all three databases, read from config now."""
    return {MY_MEMORY: config.DB_PATH, DEMO_SANDBOX: config.DEMO_DB_PATH,
            DEPENDENCY_WORKSPACE: config.DEPENDENCY_DB_PATH}


def workspace_of(store: str) -> str:
    for workspace, stores in WORKSPACES.items():
        if store in stores:
            return workspace
    raise KeyError(store)


def _in_memory(path) -> bool:
    return str(path) == ":memory:"


def _has_demo_mark(path) -> bool:
    """True if path is an SQLite file carrying scripts/dependency_demo.py's mark. Reads 72 bytes."""
    try:
        with open(path, "rb") as f:
            header = f.read(72)
    except (FileNotFoundError, NotADirectoryError):
        return False
    return len(header) == 72 and header[:16] == SQLITE_MAGIC and int.from_bytes(header[68:72], "big") == DEMO_FILE_MARK


def _compare(store: str, path, other_name: str, other_path) -> list:
    if _in_memory(path) or _in_memory(other_path):
        return []
    try:
        same = _same_file(path, other_path)
    except (OSError, ValueError) as exc:
        return [f"{store} ({path}) could not be told apart from {other_name} ({other_path}): {exc}"]
    return [f"{store} and {other_name} are the same file ({path})"] if same else []


def problems(store: str) -> list:
    """Every reason the store's database must not be opened. An empty list means it is safe."""
    paths = store_paths()
    path = paths[store]                              # KeyError for an unknown store
    found = []
    if store in (MY_MEMORY, DEMO_SANDBOX):
        other = DEMO_SANDBOX if store == MY_MEMORY else MY_MEMORY
        found += _compare(store, path, other, paths[other])
        return found
    if _in_memory(path):
        return found
    for other in (MY_MEMORY, DEMO_SANDBOX):
        found += _compare(store, path, other, paths[other])
    for protected in protected_paths()[2:]:          # the four files protected by name (the first two are above)
        found += _compare(store, path, Path(protected).name, protected)
    try:
        if _has_demo_mark(path):
            found.append(f"{store} ({path}) was created by scripts/dependency_demo.py, which manages that file itself")
    except OSError as exc:
        found.append(f"{store} ({path}) could not be examined: {exc}")
    return list(dict.fromkeys(found))                # the same problem found twice is reported once


def checked_path(store: str) -> Path:
    """The store's database path, or WorkspaceConfigError if problems(store) found anything."""
    found = problems(store)
    if found:
        raise WorkspaceConfigError(f"{store} cannot be opened safely: " + "; ".join(found) + ". "
                                   "Set its database to a separate file (see README, Configuration).")
    return store_paths()[store]
