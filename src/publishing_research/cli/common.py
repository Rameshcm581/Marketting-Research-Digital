"""Argument and output helpers shared by the command modules."""

import argparse
from typing import Any

from publishing_research.domain.enums import LlmUsePermission
from publishing_research.domain.evidence import Source
from publishing_research.domain.project import Project
from publishing_research.domain.retraction import EvidenceRecord, SourceRecord

SAMPLE_BANNER = "SYNTHETIC SAMPLE DATA - invented for testing, not market research"

Subparsers = Any  # argparse does not expose a public type for add_subparsers()


def print_banner(project: Project) -> None:
    if project.is_sample:
        print(f"*** {SAMPLE_BANNER} ***")


def add_source_arguments(parser: argparse.ArgumentParser) -> None:
    """Provenance options shared by 'source add' and the imports."""
    parser.add_argument("--title", required=True)
    parser.add_argument("--collected-on", required=True, help="YYYY-MM-DD")
    parser.add_argument("--country", required=True, help="ISO code such as US, or WW")
    parser.add_argument("--url")
    parser.add_argument("--reference", help="file, licence, or how the information was seen")
    parser.add_argument("--publisher")
    parser.add_argument(
        "--llm-permission",
        default=LlmUsePermission.UNKNOWN.value,
        help="unknown (default, blocked), allowed or prohibited",
    )
    parser.add_argument("--llm-basis", help="why LLM use is permitted; required for allowed")
    parser.add_argument(
        "--marketplace-content", action="store_true", help="blocks the content from any LLM"
    )


def source_values(args: argparse.Namespace) -> dict[str, Any]:
    return {
        "title": args.title,
        "collected_on": args.collected_on,
        "country": args.country,
        "url": args.url,
        "reference": args.reference,
        "publisher": args.publisher,
        "llm_use_permission": args.llm_permission,
        "llm_permission_basis": args.llm_basis,
        "is_marketplace_content": args.marketplace_content,
    }


def format_number(value: float) -> str:
    """Never use exponent notation: 1234567 must not appear as 1.23457e+06."""
    return str(int(value)) if value.is_integer() else repr(value)


def print_source(record: SourceRecord, indent: str = "  ") -> None:
    source: Source = record.source
    retraction = record.retraction
    marker = " ** RETRACTED **" if retraction else ""
    print(f"{indent}[S{source.id}] {source.title}{marker}")
    detail = indent + "    "
    print(
        f"{detail}{source.source_type}; collected {source.collected_on}; country {source.country}"
    )
    if source.url:
        print(f"{detail}URL: {source.url}")
    if source.reference:
        for position, line in enumerate(source.reference.splitlines()):
            print(f"{detail}{'Reference: ' if position == 0 else '           '}{line}")
    if retraction:
        print(f"{detail}Retracted {retraction.retracted_at.date()}: {retraction.reason}")
    reason = record.llm_block_reason
    print(f"{detail}LLM use: {'allowed' if reason is None else f'blocked ({reason})'}")


def print_evidence(record: EvidenceRecord, indent: str = "      ") -> None:
    item = record.evidence
    marker = "" if record.is_active else " ** RETRACTED **"
    print(
        f"{indent}[E{item.id}] {item.classification.upper()} ({item.country}){marker}: "
        f"{item.excerpt}"
    )
    detail = indent + "     "
    if item.metric_name and item.metric_value is not None:
        print(f"{detail}{item.metric_name} = {format_number(item.metric_value)} {item.metric_unit}")
    if item.period_start or item.period_end:
        print(f"{detail}Period: {item.period_start or '?'} to {item.period_end or '?'}")
    if item.method_note:
        print(f"{detail}Method: {item.method_note}")
    if record.retraction:
        print(
            f"{detail}Retracted {record.retraction.retracted_at.date()}: {record.retraction.reason}"
        )
    elif record.source_retraction:
        print(f"{detail}Withdrawn because source S{item.source_id} is retracted")
