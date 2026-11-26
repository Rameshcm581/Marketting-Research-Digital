"""`project` and `samples` commands."""

import argparse
import json
from pathlib import Path
from typing import Any

from publishing_research.cli.common import (
    SAMPLE_BANNER,
    Subparsers,
    print_banner,
    print_evidence,
    print_source,
)
from publishing_research.db.database import Database
from publishing_research.domain.enums import ProductCategory, ProductFormat
from publishing_research.domain.project import Project, ProjectCreate
from publishing_research.errors import InputError
from publishing_research.services.evidence import EvidenceService
from publishing_research.services.projects import ProjectService
from publishing_research.services.samples import load_samples

DEFAULT_SAMPLE_FILE = Path("data/samples/sample_projects.json")

# argparse destination -> ProjectCreate field
_PROJECT_ARGUMENTS = {
    "name": "name",
    "category": "category",
    "niche": "niche",
    "audience": "target_audience",
    "country": "target_country",
    "language": "language",
    "product_format": "product_format",
    "keyword": "research_keywords",
}


def register(commands: Subparsers) -> None:
    project = commands.add_parser("project", help="manage research projects")
    actions = project.add_subparsers(dest="action", required=True)

    create = actions.add_parser("create", help="create a research project")
    create.add_argument("--from-file", type=Path, help="JSON file with the project fields")
    create.add_argument("--name")
    create.add_argument("--category", help=f"one of: {', '.join(ProductCategory)}")
    create.add_argument("--niche")
    create.add_argument("--audience", help="target audience")
    create.add_argument("--country", help="ISO code such as US or GB, or WW")
    create.add_argument("--language", help="for example en or pt-BR")
    create.add_argument(
        "--format", dest="product_format", help=f"one of: {', '.join(ProductFormat)}"
    )
    create.add_argument("--keyword", action="append", help="research keyword; repeat for more")
    create.set_defaults(handler=_create)

    listing = actions.add_parser("list", help="list projects")
    listing.add_argument("--all", action="store_true", help="include archived projects")
    listing.set_defaults(handler=_list)

    for action, handler, text in (
        ("show", _show, "show a project with its sources and evidence"),
        ("archive", _change_status, "archive a project"),
        ("restore", _change_status, "restore an archived project"),
    ):
        parser = actions.add_parser(action, help=text)
        parser.add_argument("project_id", type=int)
        parser.set_defaults(handler=handler)

    samples = commands.add_parser("samples", help="synthetic sample data")
    sample_actions = samples.add_subparsers(dest="action", required=True)
    load = sample_actions.add_parser("load", help="load the sample dataset")
    load.add_argument("--file", type=Path, default=DEFAULT_SAMPLE_FILE)
    load.set_defaults(handler=_load_samples)


def _project_input(args: argparse.Namespace) -> ProjectCreate:
    given: dict[str, Any] = {
        field: getattr(args, argument)
        for argument, field in _PROJECT_ARGUMENTS.items()
        if getattr(args, argument) is not None
    }
    if args.from_file is None:
        return ProjectCreate.model_validate(given)
    if given:
        raise InputError("Use either --from-file or the individual project options, not both")
    try:
        content = json.loads(args.from_file.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise InputError(f"Cannot read project file {args.from_file}: {exc}") from exc
    return ProjectCreate.model_validate(content)


def _create(args: argparse.Namespace, database: Database) -> None:
    project = ProjectService(database).create(_project_input(args))
    print(f"Created project {project.id}: {project.name}")


def _list(args: argparse.Namespace, database: Database) -> None:
    found = ProjectService(database).list_projects(include_archived=args.all)
    if not found:
        print("No projects.")
    for project in found:
        marker = " [SAMPLE]" if project.is_sample else ""
        print(
            f"{project.id:>4}  {project.status:<8}  {project.target_country}/"
            f"{project.language}  {project.name}{marker}"
        )


def _show(args: argparse.Namespace, database: Database) -> None:
    project = ProjectService(database).get(args.project_id)
    _print_project(project, EvidenceService(database))


def _print_project(project: Project, evidence_service: EvidenceService) -> None:
    print_banner(project)
    print(f"Project {project.id}: {project.name} [{project.status}]")
    print(f"  Category:        {project.category}")
    print(f"  Niche:           {project.niche}")
    print(f"  Target audience: {project.target_audience}")
    print(f"  Country:         {project.target_country}")
    print(f"  Language:        {project.language}")
    print(f"  Format:          {project.product_format}")
    print(f"  Keywords (user input): {'; '.join(project.research_keywords)}")

    sources = evidence_service.list_source_records(project.id)
    evidence = evidence_service.list_evidence_records(project.id)
    retracted = sum(not record.is_active for record in evidence)
    suffix = f" ({retracted} retracted or withdrawn)" if retracted else ""
    print(f"Sources: {len(sources)}   Evidence records: {len(evidence)}{suffix}")
    for source in sources:
        print_source(source)
        own = [r for r in evidence if r.evidence.source_id == source.source.id]
        # An import can add thousands of records; 'evidence list' shows them all.
        for record in own[:10]:
            print_evidence(record)
        if len(own) > 10:
            print(
                f"      ... {len(own) - 10} more: evidence list {project.id} "
                f"--source-id {source.source.id}"
            )


def _change_status(args: argparse.Namespace, database: Database) -> None:
    service = ProjectService(database)
    change = service.archive if args.action == "archive" else service.restore
    project = change(args.project_id)
    print(f"Project {project.id} is now {project.status}")


def _load_samples(args: argparse.Namespace, database: Database) -> None:
    result = load_samples(database, args.file)
    print(f"*** {SAMPLE_BANNER} ***")
    print(f"Created: {', '.join(result.created) or 'none'}")
    print(f"Skipped (already loaded): {', '.join(result.skipped) or 'none'}")
