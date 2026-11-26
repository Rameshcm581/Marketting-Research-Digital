"""`audit` commands."""

import argparse
from collections import Counter

from publishing_research.cli.common import Subparsers
from publishing_research.db.database import Database
from publishing_research.domain.audit import Level
from publishing_research.services.audit import audit_database

_MAX_IDS = 8


def register(commands: Subparsers) -> None:
    group = commands.add_parser("audit", help="check stored records without changing them")
    actions = group.add_subparsers(dest="action", required=True)
    records = actions.add_parser(
        "records", help="look for misclassified metrics and possible synthetic data"
    )
    # It examines a copy, so it also works on databases that are not upgraded.
    records.set_defaults(handler=_records, needs_database=False)


def _shown(text: str) -> str:
    """Stored text must not be able to send terminal control codes."""
    return "".join(char if char.isprintable() else "?" for char in text)


def _records(args: argparse.Namespace, database: Database) -> None:
    report = audit_database(database.path)
    print(f"Audit of {_shown(str(database.path))}")
    print("A temporary copy was examined. No records were changed.")
    print(f"  Schema versions:       {', '.join(str(v) for v in report.schema_versions)}")
    print(f"  Projects:              {report.real_projects} real, {report.sample_projects} sample")
    print(f"  Metric records:        {report.metric_records}")
    print(f"  Search-volume records: {report.search_volume_records}")
    print(f"  Import batches:        {report.import_batches}")
    counts = Counter(finding.level for finding in report.findings)
    summary = ", ".join(f"{counts[level]} {level}" for level in Level)
    print(f"Findings: {summary}")
    for finding in report.findings:
        print(f"  [{finding.level}] {finding.category}: {_shown(finding.problem)}")
        print(
            f"      project {finding.project_id}, source S{finding.source_id} "
            f"'{_shown(finding.source_title)}'"
        )
        ids = ", ".join(f"E{i}" for i in finding.evidence_ids[:_MAX_IDS]) or "no metric records"
        more = len(finding.evidence_ids) - _MAX_IDS
        ids += f" and {more} more" if more > 0 else ""
        standing = (
            "source retracted"
            if finding.source_retracted
            else f"{finding.counting_as_support} of these count as keyword support"
        )
        print(f"      {ids}; {standing}")
    print("What this cannot show: where a number came from when nothing describes it, whether")
    print("a figure is true, or edited copies of other sample data. Only metric records are")
    print("examined. NO FINDINGS DOES NOT MEAN THE RECORDS ARE CORRECT.")
    if report.findings:
        print("Review each record yourself. To withdraw one: 'evidence retract' or 'source")
        print("retract' with a reason. Nothing is retracted automatically. See AUDIT.md.")
