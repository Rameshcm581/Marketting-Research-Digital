"""`keywords` and `runs` commands.

Status is always derived by the service. Rule output is labelled as a suggestion.
"""

import argparse
from collections import defaultdict

from publishing_research.cli.common import (
    Subparsers,
    format_number,
    print_banner,
    print_evidence,
    print_source,
)
from publishing_research.db.database import Database
from publishing_research.domain.enums import IdeaType, KeywordOrigin, KeywordTier, MetricKind
from publishing_research.domain.keyword import (
    Keyword,
    KeywordMetric,
    KeywordRecord,
    SupportStatus,
    supports,
)
from publishing_research.domain.project import Project
from publishing_research.services.keywords import KeywordService
from publishing_research.services.projects import ProjectService

_TIER_ORDER: tuple[KeywordTier | None, ...] = (*KeywordTier, None)


def register(commands: Subparsers) -> None:
    group = commands.add_parser("keywords", help="keyword research")
    actions = group.add_subparsers(dest="action", required=True)
    research = actions.add_parser("research", help="generate rule-based suggestions")
    research.add_argument("project_id", type=int)
    research.set_defaults(handler=_research)
    listing = actions.add_parser("list", help="list keywords and their derived status")
    listing.add_argument("project_id", type=int)
    listing.add_argument("--tier", choices=[t.value for t in KeywordTier])
    listing.add_argument("--origin", choices=[o.value for o in KeywordOrigin])
    listing.add_argument("--supported-only", action="store_true")
    listing.set_defaults(handler=_list)
    show = actions.add_parser("show", help="show one keyword with every linked metric")
    show.add_argument("keyword_id", type=int)
    show.set_defaults(handler=_show)
    ideas = actions.add_parser("ideas", help="product ideas and seasonal suggestions")
    ideas.add_argument("project_id", type=int)
    ideas.set_defaults(handler=_ideas)

    runs = commands.add_parser("runs", help="research history")
    actions = runs.add_subparsers(dest="action", required=True)
    listing = actions.add_parser("list", help="list a project's research runs")
    listing.add_argument("project_id", type=int)
    listing.set_defaults(handler=_runs)


def _origin_label(origin: KeywordOrigin) -> str:
    generated = {KeywordOrigin.RULE_GENERATED, KeywordOrigin.LLM_GENERATED}
    return f"{origin.value} (suggestion)" if origin in generated else origin.value


def _research(args: argparse.Namespace, database: Database) -> None:
    project = ProjectService(database).get(args.project_id)
    summary = KeywordService(database).research(project.id)
    print_banner(project)
    print(f"Keyword research run {summary.run_id} (rules version {summary.rules_version})")
    for tier in KeywordTier:
        added = [k for k in summary.keywords_added if k.tier is tier]
        print(f"  New {tier.value} keywords: {len(added)}")
        for keyword in added:
            print(
                f"    {keyword.text}  [{_origin_label(keyword.origin)}; "
                f"suggested intent: {keyword.intent.value}]"
            )
    print(f"  Keywords already recorded: {summary.keywords_already_recorded}")
    print(f"  New ideas: {summary.ideas_added} (already recorded: "
          f"{summary.ideas_already_recorded}); see 'keywords ideas {project.id}'")  # fmt: skip
    for note in summary.notes:
        print(f"  Note: {note}")
    print("Generated phrases are suggestions. Generating them adds no evidence of demand.")


def _provenance(metric: KeywordMetric, project: Project) -> str:
    source = metric.source_record.source
    evidence = metric.evidence_record.evidence
    elsewhere = " (not the target country)" if evidence.country != project.target_country else ""
    return (
        f"S{source.id} '{source.title}', collected {source.collected_on}, "
        f"data for {evidence.country}{elsewhere}"
    )


def _support_lines(record: KeywordRecord, project: Project) -> list[str]:
    """Summarise supporting data per source. Different exports are never combined."""
    lines = []
    trends: dict[tuple[int, str], list[KeywordMetric]] = defaultdict(list)
    for metric in record.metrics:
        if not metric.evidence_record.is_active or not metric.source_record.is_active:
            continue
        if metric.metric_kind is MetricKind.RELATIVE_INTEREST:
            key = (metric.source_record.source.id, metric.evidence_record.evidence.country)
            trends[key].append(metric)
        elif supports(record.keyword, metric):
            evidence = metric.evidence_record.evidence
            assert evidence.metric_value is not None  # noqa: S101
            lines.append(
                f"search_volume {format_number(evidence.metric_value)} searches_per_month "
                f"({evidence.classification.value}), {evidence.period_start} to "
                f"{evidence.period_end}; E{evidence.id}, {_provenance(metric, project)}"
            )
    for group in trends.values():
        supporting = any(supports(record.keyword, m) for m in group)
        all_zero = all(m.evidence_record.evidence.metric_value == 0 for m in group)
        if not supporting and all_zero:
            # Saying nothing here could be read as "nobody searches for this".
            lines.append(
                f"relative_interest (Google Trends index, NOT search volume): all {len(group)} "
                "stored point(s) are 0. This does NOT show that there were no searches; "
                f"{_provenance(group[0], project)}"
            )
        # Otherwise show an export only if at least one of its points supports the keyword.
        if not supporting:
            continue
        items = [m.evidence_record.evidence for m in group]
        values = [e.metric_value for e in items if e.metric_value is not None]
        starts = [e.period_start for e in items if e.period_start]
        ends = [e.period_end for e in items if e.period_end]
        above_zero = sum(value > 0 for value in values)
        # No lowest or average: "<1" values are not stored, so either would be too high.
        lines.append(
            "relative_interest (Google Trends index, NOT search volume): highest "
            f"{format_number(max(values))}; {len(values)} numeric point(s), {above_zero} above "
            f"zero, from {min(starts)} to {max(ends)} ('<1' values are not stored); "
            f"{_provenance(group[0], project)}"
        )
    return lines


def _heading(keyword: Keyword) -> str:
    tier = keyword.tier.value if keyword.tier else "unassigned"
    return (
        f"[K{keyword.id}] {keyword.text}\n"
        f"      tier: {tier}; suggested intent: {keyword.intent.value}; "
        f"origin: {_origin_label(keyword.origin)}"
    )


def _list(args: argparse.Namespace, database: Database) -> None:
    project = ProjectService(database).get(args.project_id)
    records = KeywordService(database).list_keywords(project.id)
    if args.tier:
        records = [r for r in records if r.keyword.tier == args.tier]
    if args.origin:
        records = [r for r in records if r.keyword.origin == args.origin]
    if args.supported_only:
        records = [r for r in records if r.status is SupportStatus.SUPPORTED]
    records.sort(key=lambda r: (_TIER_ORDER.index(r.keyword.tier), r.keyword.id))
    print_banner(project)
    supported = sum(r.status is SupportStatus.SUPPORTED for r in records)
    print(f"Keywords for project {project.id}: {len(records)} ({supported} supported by data)")
    print("Tiers and intents are rule-based suggestions.")
    print(
        "A supported status means only that a sourced measurement above zero is linked. "
        "It does not say that demand is high."
    )
    for record in records:
        print(f"  {_heading(record.keyword)}")
        print(f"      status: {record.status.value}")
        for line in _support_lines(record, project):
            print(f"        - {line}")


def _show(args: argparse.Namespace, database: Database) -> None:
    record = KeywordService(database).get_keyword(args.keyword_id)
    project = ProjectService(database).get(record.keyword.project_id)
    print_banner(project)
    print(_heading(record.keyword))
    if record.keyword.intent_signal:
        print(f"      intent rule matched the word(s): {record.keyword.intent_signal}")
    print(f"      status: {record.status.value}")
    for line in _support_lines(record, project):
        print(f"        - {line}")
    print(f"Linked metric records: {len(record.metrics)}")
    shown_sources: set[int] = set()
    for metric in record.metrics:
        source_id = metric.source_record.source.id
        if source_id not in shown_sources:
            shown_sources.add(source_id)
            print_source(metric.source_record)
        counts = "counts" if supports(record.keyword, metric) else "does not count"
        print(f"      {metric.metric_kind.value} ({counts} towards support)")
        print_evidence(metric.evidence_record)


def _ideas(args: argparse.Namespace, database: Database) -> None:
    project = ProjectService(database).get(args.project_id)
    ideas = KeywordService(database).list_ideas(project.id)
    print_banner(project)
    print(f"Ideas for project {project.id}. All are SUGGESTIONS with no demand data.")
    print("Related products:")
    related = [i for i in ideas if i.idea_type is IdeaType.RELATED_PRODUCT]
    for idea in related:
        print(f"  - {idea.title}  [{_origin_label(idea.origin)}]")
    if not related:
        print("  none")
    print("Seasonal opportunities (months in which the occasion falls, not measured demand):")
    seasonal = [i for i in ideas if i.idea_type is IdeaType.SEASONAL_OPPORTUNITY]
    for idea in seasonal:
        months = ", ".join(f"{m:02d}" for m in idea.months or ())
        print(
            f"  - {idea.title}  ({idea.occasion}, {idea.country}, month(s) {months})  "
            f"[{_origin_label(idea.origin)}]"
        )
    if not seasonal:
        print("  none")
    if not ideas:
        print(f"Run 'keywords research {project.id}' to generate ideas.")


def _runs(args: argparse.Namespace, database: Database) -> None:
    project = ProjectService(database).get(args.project_id)
    runs = KeywordService(database).list_runs(project.id)
    print_banner(project)
    print(f"Research runs for project {project.id}: {len(runs)}")
    for run in runs:
        detail = run.parameters.get("file_name") or (
            f"rules version {run.parameters.get('rules_version')}"
        )
        print(f"  [{run.id}] {run.started_at:%Y-%m-%d %H:%M} UTC  {run.agent}  {run.status}  "
              f"{detail}")  # fmt: skip
