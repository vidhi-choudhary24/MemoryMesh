"""Check a database's schema version, or migrate a COPY of it. Never changes the database you name.

Usage (from the project folder):
    python scripts/migrate.py status data/memorymesh.db
        Read-only: the database's schema version and any pending migrations.
    python scripts/migrate.py copy data/memorymesh.db data/memorymesh_migrated.db
        Copies the database to a NEW file, migrates the copy and verifies that every existing record is
        unchanged (row fingerprints) and that SQLite's integrity check passes.

The source is always opened read-only. `copy` refuses to overwrite an existing file, and refuses to
write to your memory database or the demo database (as set in .env). There is no in-place mode: using a
migrated copy instead of an original is a separate, deliberate step (see README, "Schema versions").
"""
import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from memorymesh import schema  # noqa: E402


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    status = sub.add_parser("status", help="show the schema version (read-only)")
    status.add_argument("database")
    copy = sub.add_parser("copy", help="migrate a copy into a new file")
    copy.add_argument("source")
    copy.add_argument("destination")
    args = parser.parse_args(argv)

    try:
        if args.command == "status":
            conn = schema.open_read_only(args.database)
            try:
                state = schema.status(conn)
            finally:
                conn.close()
            print(state.message)
            for item in state.pending:
                print(f"  pending: {item}")
            return 0 if state.state != schema.NEWER else 1

        report = schema.migrate_copy(args.source, args.destination)
    except (OSError, ValueError, schema.SchemaError) as exc:
        print(f"Refused: {exc}")
        return 1
    print(f"Migrated copy written to {report.destination}")
    print(f"  schema version {report.version_before} -> {report.version_after}; "
          f"applied: {list(report.applied) or 'none (already up to date)'}")
    print(f"  {len(report.preserved_tables)} tables verified unchanged: {', '.join(report.preserved_tables)}")
    print(f"  integrity check: {report.integrity}")
    print(f"The source {report.source} was opened read-only and not changed.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
