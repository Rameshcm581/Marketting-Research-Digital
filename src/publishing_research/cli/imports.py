"""`import` commands."""

import argparse
from pathlib import Path

from publishing_research.cli.common import (
    Subparsers,
    add_source_arguments,
    print_banner,
    source_values,
)
from publishing_research.db.database import Database
from publishing_research.domain.enums import SourceType
from publishing_research.domain.imports import (
    ImportProvenance,
    ImportSourceDetails,
    ImportSummary,
)
from publishing_research.domain.metrics import SEARCH_VOLUME_SOURCE_TYPES
from publishing_research.errors import InputError
from publishing_research.services.imports import ImportService, check_trends_export
from publishing_research.services.projects import ProjectService


def register(commands: Subparsers) -> None:
    group = commands.add_parser("import", help="import CSV files")
    actions = group.add_subparsers(dest="action", required=True)
    for action, handler, text in (
        ("keywords", _keywords, "import search volumes from a tool you are licensed to use"),
        ("trends", _trends, "import a Google Trends export (relative interest, not volume)"),
    ):
        parser = actions.add_parser(action, help=text)
        parser.add_argument("project_id", type=int)
        parser.add_argument("--file", type=Path, required=True)
        if action == "keywords":
            parser.add_argument(
                "--source-type",
                required=True,
                help=f"one of: {', '.join(SEARCH_VOLUME_SOURCE_TYPES)}",
            )
        add_source_arguments(parser)
        parser.add_argument(
            "--allow-same-content",
            metavar="REASON",
            help="import data another batch already holds; say why it is separate data",
        )
        parser.add_argument(
            "--override-sample-history",
            metavar="REASON",
            help="real project: import figures that match sample-project history; say why "
            "they are real. Never overrides shipped, marked or declared synthetic data",
        )
        origin = parser.add_mutually_exclusive_group()
        origin.add_argument(
            "--confirm-sample-history",
            action="store_true",
            help="sample project: accept that data not identified as synthetic becomes "
            "sample-project history",
        )
        origin.add_argument(
            "--declare-synthetic",
            action="store_true",
            help="sample project: this data is synthetic; real projects will always refuse it",
        )
        parser.set_defaults(handler=handler)
    check = actions.add_parser(
        "trends-check", help="dry run: can a Trends export be read? Saves nothing"
    )
    check.add_argument("--file", type=Path, required=True)
    check.add_argument("--country", required=True, help="ISO code such as US, or WW")
    check.add_argument("--collected-on", help="YYYY-MM-DD; today if left out")
    check.set_defaults(handler=_trends_check, needs_database=False)
    listing = actions.add_parser("list", help="list a project's imports")
    listing.add_argument("project_id", type=int)
    listing.set_defaults(handler=_list)


def _keywords(args: argparse.Namespace, database: Database) -> None:
    if args.source_type not in {t.value for t in SourceType}:
        allowed = ", ".join(SEARCH_VOLUME_SOURCE_TYPES)
        raise InputError(f"--source-type must be one of: {allowed}")
    summary = ImportService(database).import_keyword_metrics(
        args.project_id,
        args.file,
        source_type=SourceType(args.source_type),
        details=ImportSourceDetails.model_validate(source_values(args)),
        same_content_reason=args.allow_same_content,
        history_override_reason=args.override_sample_history,
        confirm_sample_history=args.confirm_sample_history,
        declare_synthetic=args.declare_synthetic,
    )
    _print_summary(summary, database)


def _trends(args: argparse.Namespace, database: Database) -> None:
    summary = ImportService(database).import_google_trends(
        args.project_id,
        args.file,
        details=ImportSourceDetails.model_validate(source_values(args)),
        same_content_reason=args.allow_same_content,
        history_override_reason=args.override_sample_history,
        confirm_sample_history=args.confirm_sample_history,
        declare_synthetic=args.declare_synthetic,
    )
    _print_summary(summary, database)


_SYNTHETIC_REASONS = {
    "sample_project": "sample project",
    "file_marker": "marker line",
    "shipped_sample_content": "shipped sample figures",
    "declared_synthetic": "declared synthetic",
    "identified_earlier": "figures identified earlier",
}


def _data_origin(provenance: ImportProvenance) -> str:
    if provenance.identified_synthetic:
        reasons = ", ".join(_SYNTHETIC_REASONS[r] for r in provenance.synthetic_reasons)
        return f"SYNTHETIC ({reasons})"
    if provenance.synthetic:
        return "sample project; NOT identified as synthetic (carries the sample-data flag)"
    return "not identified as synthetic (where figures came from cannot be verified)"


def _print_summary(summary: ImportSummary, database: Database) -> None:
    batch = summary.batch
    print_banner(ProjectService(database).get(batch.project_id))
    print(f"Import complete: batch {batch.id} ({batch.import_type})")
    print(f"  File:                    {batch.file_name}")
    print(f"  SHA-256:                 {batch.checksum}")
    print(f"  Data fingerprint:        {summary.provenance.content_fingerprint}")
    print(f"  Metric type:             {summary.provenance.metric_type}")
    print(f"  Source type:             {summary.provenance.source_type}")
    print(f"  Data origin:             {_data_origin(summary.provenance)}")
    print(f"  Project / source / run:  {batch.project_id} / S{batch.source_id} / {batch.run_id}")
    print(f"  Data rows read:          {batch.data_rows}")
    print(f"  Evidence records saved:  {batch.evidence_created}")
    print(f"  Values skipped:          {batch.values_skipped}")
    print(f"  Keywords in file:        {summary.keywords_in_file}")
    print(f"  New imported keywords:   {batch.keywords_created}")
    print(f"  Your keywords recorded:  {summary.seed_keywords_recorded}")
    print(f"  Countries:               {', '.join(summary.countries)}")
    print(f"  Period covered:          {summary.period_start} to {summary.period_end}")
    for note in summary.notes:
        print(f"  Note: {note}")


def _trends_check(args: argparse.Namespace, _: Database) -> None:
    result = check_trends_export(args.file, country=args.country, collected_on=args.collected_on)
    print("Google Trends export check. Nothing was imported or saved.")
    print("Search terms, cell text and values are not shown. Read this before sharing it.")
    facts = result.facts
    print(f"  Size:          {facts.size_bytes} bytes")
    print(f"  Encoding:      {facts.encoding}")
    print(f"  Line endings:  {facts.line_endings}")
    print(f"  First {len(facts.shape)} line(s), by kind of cell:")
    for number, shape in enumerate(facts.shape, start=1):
        print(f"    {number}: {shape}")
    export = result.accepted
    if export is None:
        print(f"Parser result: REJECTED, {len(result.errors)} problem(s)")
        for error in result.errors[:20]:
            print(f"  {error}")
        if len(result.errors) > 20:
            print(f"  ... and {len(result.errors) - 20} more")
        raise InputError("The parser did not accept this export. See TRENDS_VALIDATION.md.")
    print("Parser result: ACCEPTED")
    print(f"  Date column:        {export.period_column}")
    print(f"  Category lines:     {export.preamble_lines}")
    print(f"  Data rows:          {export.data_rows}")
    print(f"  Period:             {export.first_date} to {export.last_date}")
    print(f"  Gaps between rows:  {export.gaps}")
    geography = (
        "named in the headings and checked against --country"
        if export.geography_in_file
        else "NOT named in the file; --country is used as you gave it"
    )
    print(f"  Geography:          {geography}")
    print(f"  Unfinished periods: {export.unfinished_periods} (still running on --collected-on)")
    print(f"  Search terms:       {len(export.terms)}")
    for number, term in enumerate(export.terms, start=1):
        print(
            f"    term {number}: {term.numeric} number(s), of which {term.zeros} zero; "
            f"{term.below_one} '<1' (not stored)"
        )
    print(
        "ACCEPTED means the parser can read this layout. It does NOT show that the values "
        "were read correctly: compare them by hand, as TRENDS_VALIDATION.md describes."
    )


def _list(args: argparse.Namespace, database: Database) -> None:
    project = ProjectService(database).get(args.project_id)
    print_banner(project)
    records = ImportService(database).list_imports(project.id)
    print(f"Imports for project {project.id}: {len(records)}")
    for record in records:
        batch = record.batch
        marker = "" if record.source_record.is_active else "  ** SOURCE RETRACTED **"
        print(
            f"  [{batch.id}] {batch.imported_at.date()}  {batch.import_type}  {batch.file_name}  "
            f"rows {batch.data_rows}, evidence {batch.evidence_created}, "
            f"source S{batch.source_id}, sha256 {batch.checksum[:12]}{marker}"
        )
        source = record.source_record.source
        if record.provenance is not None and record.provenance.identified_synthetic:
            origin = "SYNTHETIC"
        elif source.is_synthetic:
            origin = "sample project, not identified as synthetic"
        else:
            origin = "not identified as synthetic"
        print(f"      {record.metric_type} from {source.source_type}; data origin: {origin}")
        if record.provenance is not None and record.provenance.history_override_reason:
            held = ", ".join(str(b) for b in record.provenance.history_override_matches)
            print(
                f"      Sample-history override: batch {batch.id} matches sample batch(es) "
                f"{held}; reason: {record.provenance.history_override_reason}"
            )
        if record.provenance is None:
            print("      Saved before content fingerprints were recorded.")
        elif record.provenance.same_content_reason is not None:
            held = ", ".join(str(b) for b in record.provenance.same_content_as)
            print(
                f"      Same data as batch {held}, imported on purpose: "
                f"{record.provenance.same_content_reason}"
            )
