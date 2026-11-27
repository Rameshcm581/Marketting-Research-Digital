"""Commands for approved model requests and the retention of their text.

No command here, or anywhere, sends anything to a model.
"""

import argparse
from collections.abc import Sequence
from datetime import UTC, datetime

from publishing_research.cli.common import Subparsers
from publishing_research.db.database import Database
from publishing_research.domain.llm_requests import (
    RETENTION_DAYS,
    DeletionSelection,
    ReasonGiven,
    RequestStatus,
)
from publishing_research.errors import ResearchAssistantError
from publishing_research.services.llm_requests import RequestService

_CLEANUP_PENDING = (
    "The text is deleted from the records, but the database files have NOT been cleaned, "
    "so it may remain in them. Close other commands and run 'pr-assistant llm-requests "
    "cleanup'."
)


def register(commands: Subparsers) -> None:
    group = commands.add_parser(
        "llm-requests", help="approved model requests and retention of their text"
    )
    actions = group.add_subparsers(dest="action", required=True)

    listing = actions.add_parser("list", help="list requests; never shows their text")
    listing.add_argument("--project", type=int)
    listing.set_defaults(handler=_list)

    for name, handler, text in (
        ("cancel", _cancel, "cancel a request that has not started transmitting"),
        ("close", _close, "end a request left transmitting for over an hour"),
    ):
        action = actions.add_parser(name, help=text)
        action.add_argument("request_id", type=int)
        action.add_argument("--reason", required=True)
        action.set_defaults(handler=handler)

    delete = actions.add_parser(
        "delete-content", help="delete the stored text of finished requests"
    )
    which = delete.add_mutually_exclusive_group(required=True)
    which.add_argument(
        "--expired", action="store_true", help=f"all older than {RETENTION_DAYS} days"
    )
    which.add_argument("--request", type=int, action="append", help="may be repeated")
    which.add_argument("--project", type=int)
    which.add_argument("--source", type=int, help="all that used this source")
    delete.add_argument("--reason", help="required unless --expired; do not paste request text")
    delete.add_argument("--dry-run", action="store_true", help="show what would be deleted")
    delete.set_defaults(handler=_delete)

    cleanup = actions.add_parser("cleanup", help="finish cleaning files after a deletion")
    cleanup.set_defaults(handler=_cleanup)


def _text_state(status: RequestStatus, now: datetime) -> str:
    if status.content_stored:
        return "stored, retention period over" if status.is_expired(now) else "stored"
    pending = ", file cleanup pending" if status.cleanup_pending else ""
    when = status.content_deleted_at.date().isoformat() if status.content_deleted_at else "?"
    return f"deleted {when}{pending}"


def _show(statuses: Sequence[RequestStatus]) -> None:
    now = datetime.now(UTC)
    for status in statuses:
        print(
            f"  [R{status.request_id}] project {status.project_id} {status.task.value} "
            f"{status.provider}/{status.model}  {status.state.value}\n"
            f"      created {status.created_at.date()}  expires {status.expires_at.date()}"
            f"  text: {_text_state(status, now)}"
        )


def _list(args: argparse.Namespace, database: Database) -> None:
    statuses = RequestService(database).list_requests(args.project)
    print(f"Requests: {len(statuses)}")
    _show(statuses)


def _cancel(args: argparse.Namespace, database: Database) -> None:
    RequestService(database).cancel(args.request_id, ReasonGiven(reason=args.reason))
    print(f"Request {args.request_id} cancelled. Nothing of it was sent.")


def _close(args: argparse.Namespace, database: Database) -> None:
    RequestService(database).close_abandoned(args.request_id, ReasonGiven(reason=args.reason))
    print(
        f"Request {args.request_id} recorded as failed. It MAY HAVE BEEN SENT and cannot "
        "be recalled."
    )


def _delete(args: argparse.Namespace, database: Database) -> None:
    selection = DeletionSelection(
        expired=args.expired,
        request_ids=tuple(args.request or ()),
        project_id=args.project,
        source_id=args.source,
    )
    reason = None if args.reason is None else ReasonGiven(reason=args.reason)
    service = RequestService(database)
    if args.dry_run:
        plan = service.plan_deletion(selection)
        print(f"Dry run: nothing was changed. Text that would be deleted: {len(plan.eligible)}")
        _show(plan.eligible)
        for request_id, why in plan.skipped:
            print(f"  Would keep R{request_id}: {why}")
        return
    result = service.delete_content(selection, reason)
    named = ", ".join(f"R{i}" for i in result.deleted)
    batch = f" (deletion batch {result.batch_id}): {named}" if result.batch_id else ""
    print(f"Deleted the stored text of {len(result.deleted)} request(s){batch}")
    for request_id, why in result.skipped:
        print(f"  Kept R{request_id}: {why}")
    if result.deleted:
        print(
            "Sources, evidence, keywords and projects are unchanged. Backups made earlier "
            "still hold the text."
        )
    if not result.cleanup_complete:
        raise ResearchAssistantError(_CLEANUP_PENDING)


def _cleanup(args: argparse.Namespace, database: Database) -> None:
    if not RequestService(database).complete_cleanups():
        raise ResearchAssistantError(_CLEANUP_PENDING)
    print("No file cleanup is pending.")
