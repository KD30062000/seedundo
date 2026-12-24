"""Command line interface; undo previews by default."""
import argparse
import json
from dataclasses import asdict

from sqlalchemy import create_engine
from sqlalchemy.exc import SQLAlchemyError

from .core import SeedError, SeedManager


def main():
    parser = argparse.ArgumentParser(description="SeedUndo: SQLite and PostgreSQL development batches")
    parser.add_argument("--database", required=True, help="SQLAlchemy SQLite or PostgreSQL database URL")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("list")
    undo = commands.add_parser("undo")
    undo.add_argument("name")
    modes = undo.add_mutually_exclusive_group()
    modes.add_argument("--dry-run", action="store_true", help="Preview (default)")
    modes.add_argument("--apply", action="store_true", help="Actually delete tracked rows")
    args = parser.parse_args()
    engine = create_engine(args.database)
    try:
        manager = SeedManager(engine)
        result = manager.list() if args.command == "list" else asdict(manager.undo(args.name, dry_run=not args.apply))
        print(json.dumps(result, indent=2))
        return 2 if isinstance(result, dict) and result.get("status") == "blocked" else 0
    except (SeedError, SQLAlchemyError) as exc:
        parser.exit(2, f"seedundo: {exc}\n")
    finally:
        engine.dispose()
