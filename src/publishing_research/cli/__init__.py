"""Command-line interface. It parses arguments, calls services and prints results.

Each module in this package registers one command group.
"""

import argparse
import logging
import sys
from collections.abc import Sequence
from pathlib import Path

from pydantic import ValidationError

from publishing_research.cli import audit, evidence, imports, keywords, llm_requests, projects
from publishing_research.config import load_settings
from publishing_research.db.database import Database
from publishing_research.errors import ImportRejectedError, ResearchAssistantError
from publishing_research.logging_setup import configure_logging

logger = logging.getLogger("publishing_research.cli")

_MAX_ERRORS_SHOWN = 50


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="pr-assistant", description="Digital Publishing Market Research Assistant"
    )
    parser.add_argument("--db", type=Path, help="database file (overrides PR_DATABASE_PATH)")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("init-db", help="create or upgrade the database")
    for module in (projects, evidence, imports, keywords, audit, llm_requests):
        module.register(commands)
    return parser


def _printable(message: str) -> str:
    """Errors can repeat text from a file; stop it from sending terminal control codes."""
    return "".join(char if char.isprintable() or char == "\n" else "?" for char in message)


def _report(message: str) -> None:
    print(_printable(message), file=sys.stderr)


def _run(args: argparse.Namespace, database: Database) -> None:
    if args.command == "init-db":
        applied = database.migrate()
        state = f"applied migrations {applied}" if applied else "already up to date"
        print(f"Database {database.path}: {state}")
        return
    if getattr(args, "needs_database", True):
        database.check_ready()
    args.handler(args, database)


def _describe(error: ValidationError) -> str:
    # Input values are left out on purpose; they may be long or sensitive.
    lines = [
        f"  {'.'.join(str(part) for part in item['loc']) or 'input'}: {item['msg']}"
        for item in error.errors(include_url=False, include_input=False)
    ]
    return "Invalid input:\n" + "\n".join(lines)


def _describe_rejection(error: ImportRejectedError) -> str:
    lines = [f"  {item}" for item in error.errors[:_MAX_ERRORS_SHOWN]]
    hidden = len(error.errors) - _MAX_ERRORS_SHOWN
    if hidden > 0:
        lines.append(f"  ... and {hidden} more")
    return f"Import rejected: {len(error.errors)} problem(s). Nothing was written.\n" + "\n".join(
        lines
    )


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        settings = load_settings()
        configure_logging(settings)
        _run(args, Database(args.db or settings.database_path))
    except ValidationError as exc:
        _report(_describe(exc))
        return 1
    except ImportRejectedError as exc:
        _report(_describe_rejection(exc))
        return 1
    except ResearchAssistantError as exc:
        _report(f"Error: {exc}")
        return 1
    except Exception:
        logger.exception("Unexpected error")
        return 70
    return 0
