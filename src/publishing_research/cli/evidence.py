"""`source` and `evidence` commands. There are no edit or delete commands."""

import argparse

from publishing_research.cli.common import (
    Subparsers,
    add_source_arguments,
    print_banner,
    print_evidence,
    print_source,
    source_values,
)
from publishing_research.db.database import Database
from publishing_research.domain.enums import EvidenceClassification, SourceType
from publishing_research.domain.evidence import EvidenceCreate, SourceCreate, marketplace_signal
from publishing_research.domain.retraction import RetractionCreate
from publishing_research.errors import InputError
from publishing_research.services.evidence import EvidenceService
from publishing_research.services.projects import ProjectService

_EVIDENCE_FIELDS = (
    "classification",
    "excerpt",
    "metric_name",
    "metric_value",
    "metric_unit",
    "method_note",
    "country",
    "period_start",
    "period_end",
)


def register(commands: Subparsers) -> None:
    source = commands.add_parser("source", help="manage sources")
    actions = source.add_subparsers(dest="action", required=True)
    add = actions.add_parser("add", help="record where information came from")
    add.add_argument("project_id", type=int)
    add.add_argument("--type", required=True, help=f"one of: {', '.join(SourceType)}")
    add_source_arguments(add)
    add.set_defaults(handler=_add_source)
    listing = actions.add_parser("list", help="list a project's sources, retracted ones too")
    listing.add_argument("project_id", type=int)
    listing.set_defaults(handler=_list_sources)
    retract = actions.add_parser("retract", help="withdraw a source and all its evidence")
    retract.add_argument("source_id", type=int)
    retract.add_argument("--reason", required=True)
    retract.set_defaults(handler=_retract_source)

    evidence = commands.add_parser("evidence", help="manage evidence")
    actions = evidence.add_subparsers(dest="action", required=True)
    add = actions.add_parser("add", help="record what a source showed")
    add.add_argument("source_id", type=int)
    add.add_argument(
        "--classification", required=True, help=f"one of: {', '.join(EvidenceClassification)}"
    )
    add.add_argument("--excerpt", required=True, help="the text or figures that support it")
    add.add_argument("--metric-name")
    add.add_argument("--metric-value")
    add.add_argument("--metric-unit")
    add.add_argument("--method-note", help="required for an estimate")
    add.add_argument("--country", help="defaults to the source's country")
    add.add_argument("--period-start", help="YYYY-MM-DD")
    add.add_argument("--period-end", help="YYYY-MM-DD")
    add.set_defaults(handler=_add_evidence)
    listing = actions.add_parser("list", help="list a project's evidence, retracted too")
    listing.add_argument("project_id", type=int)
    listing.add_argument("--source-id", type=int)
    listing.set_defaults(handler=_list_evidence)
    retract = actions.add_parser("retract", help="withdraw one evidence record")
    retract.add_argument("evidence_id", type=int)
    retract.add_argument("--reason", required=True)
    retract.set_defaults(handler=_retract_evidence)


def _add_source(args: argparse.Namespace, database: Database) -> None:
    if args.type == SourceType.GOOGLE_TRENDS_EXPORT:
        print("Note: to load figures from a Trends CSV file, use 'import trends'.")
    data = SourceCreate.model_validate({**source_values(args), "source_type": args.type})
    source = EvidenceService(database).add_source(args.project_id, data)
    marked = ""
    if source.is_marketplace_content:
        found = marketplace_signal(
            url=source.url,
            title=source.title,
            reference=source.reference,
            publisher=source.publisher,
        )
        why = f": {found}" if found else ""
        marked = f" (marked as marketplace content{why})"
    print(f"Added source {source.id} to project {source.project_id}{marked}")


def _list_sources(args: argparse.Namespace, database: Database) -> None:
    project = ProjectService(database).get(args.project_id)
    print_banner(project)
    records = EvidenceService(database).list_source_records(project.id)
    print(f"Sources for project {project.id}: {len(records)}")
    for record in records:
        print_source(record)


def _retract_source(args: argparse.Namespace, database: Database) -> None:
    data = RetractionCreate(reason=args.reason)
    EvidenceService(database).retract_source(args.source_id, data)
    print(f"Retracted source {args.source_id}. It and its evidence remain in the history.")


def _add_evidence(args: argparse.Namespace, database: Database) -> None:
    values = {name: getattr(args, name) for name in _EVIDENCE_FIELDS}
    data = EvidenceCreate.model_validate({**values, "source_id": args.source_id})
    evidence = EvidenceService(database).add_evidence(data)
    print(f"Added evidence {evidence.id} to source {evidence.source_id}")


def _list_evidence(args: argparse.Namespace, database: Database) -> None:
    project = ProjectService(database).get(args.project_id)
    service = EvidenceService(database)
    records = service.list_evidence_records(project.id)
    if args.source_id is not None:
        if all(s.id != args.source_id for s in service.list_sources(project.id)):
            raise InputError(f"Source {args.source_id} is not part of project {project.id}")
        records = [r for r in records if r.evidence.source_id == args.source_id]
    print_banner(project)
    print(f"Evidence for project {project.id}: {len(records)}")
    for record in records:
        print(f"  Source S{record.evidence.source_id}")
        print_evidence(record, indent="    ")


def _retract_evidence(args: argparse.Namespace, database: Database) -> None:
    data = RetractionCreate(reason=args.reason)
    EvidenceService(database).retract_evidence(args.evidence_id, data)
    print(f"Retracted evidence {args.evidence_id}. It remains in the history.")
