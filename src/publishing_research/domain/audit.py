"""Rules for auditing stored records. They only describe; they never change anything.

A finding is a reason for a person to look. No finding does not mean a record is
right: where a number came from cannot be worked out from the number.
"""

import re
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import date
from enum import StrEnum

from publishing_research.domain.enums import MetricKind
from publishing_research.domain.imports import IDENTIFYING_REASONS
from publishing_research.domain.provenance import (
    SHIPPED_SAMPLE_POINTS,
    DataPoint,
    figures_fingerprint,
    is_search_volume_claim,
    mentions_google_trends,
)

_TRENDS_EXPORT_NAME = re.compile(r"time_series_|multitimeline", re.IGNORECASE)
_VOLUME_WORDS = re.compile(r"search|volume", re.IGNORECASE)
_SYNTHETIC_WORDS = re.compile(r"synthetic|sample data", re.IGNORECASE)
_TRENDS_SOURCE = "google_trends_export"


class Level(StrEnum):
    LIKELY_WRONG = "LIKELY WRONG"
    REVIEW = "REVIEW"
    WEAK_HINT = "WEAK HINT"


class Category(StrEnum):
    METRIC = "metric classification"
    SYNTHETIC = "possible synthetic data"


@dataclass(frozen=True)
class AuditProject:
    id: int
    is_sample: bool


@dataclass(frozen=True)
class AuditSource:
    id: int
    project_id: int
    source_type: str
    title: str
    url: str | None
    reference: str | None
    publisher: str | None
    flagged_synthetic: bool
    retracted: bool


@dataclass(frozen=True)
class AuditMetric:
    evidence_id: int
    source_id: int
    name: str
    value: float
    unit: str | None
    excerpt: str
    method_note: str | None
    country: str
    period_start: date | None
    period_end: date | None
    keyword_key: str | None  # set when an import linked this record to a keyword
    linked_kind: str | None
    retracted: bool  # the record itself or its source

    @property
    def counts_as_support(self) -> bool:
        return self.linked_kind is not None and self.value > 0 and not self.retracted


@dataclass(frozen=True)
class AuditBatch:
    id: int
    project_id: int
    source_id: int
    kind: MetricKind
    file_name: str
    synthetic_reasons: tuple[str, ...]  # empty for batches saved before they were recorded
    override_reason: str | None


@dataclass(frozen=True)
class AuditData:
    schema_versions: tuple[int, ...]
    projects: dict[int, AuditProject]
    sources: dict[int, AuditSource]
    metrics: tuple[AuditMetric, ...]
    batches: tuple[AuditBatch, ...]


@dataclass(frozen=True)
class Finding:
    level: Level
    category: Category
    problem: str
    project_id: int
    source_id: int
    source_title: str
    source_retracted: bool
    evidence_ids: tuple[int, ...]
    counting_as_support: int


@dataclass
class _Collector:
    data: AuditData
    found: dict[tuple[Level, Category, str, int], dict[int, AuditMetric]] = field(
        default_factory=dict
    )

    def add(
        self,
        level: Level,
        category: Category,
        problem: str,
        source_id: int,
        metrics: Iterable[AuditMetric],
    ) -> None:
        records = self.found.setdefault((level, category, problem, source_id), {})
        records.update({m.evidence_id: m for m in metrics})

    def findings(self) -> tuple[Finding, ...]:
        order = list(Level)
        result = []
        for (level, category, problem, source_id), records in self.found.items():
            source = self.data.sources[source_id]
            result.append(
                Finding(
                    level,
                    category,
                    problem,
                    source.project_id,
                    source_id,
                    source.title,
                    source.retracted,
                    tuple(sorted(records)),
                    sum(m.counts_as_support for m in records.values()),
                )
            )
        return tuple(sorted(result, key=lambda f: (order.index(f.level), f.source_id, f.problem)))


def is_claimed_search_volume(metric: AuditMetric) -> bool:
    return (
        is_search_volume_claim(metric.name, metric.unit)
        or metric.linked_kind == MetricKind.SEARCH_VOLUME.value
    )


def _check_classification(collector: _Collector) -> None:
    data = collector.data
    imported = {batch.source_id for batch in data.batches}
    for metric in data.metrics:
        source = data.sources[metric.source_id]
        relative = metric.name == MetricKind.RELATIVE_INTEREST.value
        texts = {
            "title": source.title,
            "publisher": source.publisher,
            "URL": source.url,
            "reference": source.reference,
            # Import-written text on relative interest rightly names Google Trends.
            "method note": None if relative else metric.method_note,
            "excerpt": None if metric.source_id in imported else metric.excerpt,
        }
        named = [name for name, text in texts.items() if mentions_google_trends(text)]
        from_trends = source.source_type == _TRENDS_SOURCE
        tie = "; ".join(
            (["Google Trends source type"] if from_trends else [])
            + ([f"Google Trends named in {', '.join(named)}"] if named else [])
        )

        def add(level: Level, problem: str, metric: AuditMetric = metric) -> None:
            collector.add(level, Category.METRIC, problem, metric.source_id, [metric])

        if is_claimed_search_volume(metric):
            if tie:
                add(Level.LIKELY_WRONG, f"recorded as search volume but tied to Trends: {tie}")
        elif not relative and tie:
            suspicious = from_trends or _VOLUME_WORDS.search(f"{metric.name} {metric.unit}")
            kind = "looks like search volume" if suspicious else "check what it measures"
            add(Level.REVIEW, f"metric '{metric.name}' ({kind}) tied to Trends: {tie}")
        if relative and (not from_trends or not 0 <= metric.value <= 100):
            add(Level.REVIEW, "relative_interest outside a Trends source or outside 0 to 100")


def _points(metrics: Iterable[AuditMetric]) -> list[DataPoint]:
    return [
        DataPoint(m.keyword_key, m.country, m.period_start, m.period_end, int(m.value))
        for m in metrics
        if m.keyword_key is not None and m.period_start is not None and m.period_end is not None
    ]


def _check_batches(collector: _Collector) -> None:
    data = collector.data
    by_source: dict[int, list[AuditMetric]] = {}
    for metric in data.metrics:
        # Only what the import itself saved; later manual records are not part of it.
        if metric.linked_kind is not None:
            by_source.setdefault(metric.source_id, []).append(metric)
    # "<1" cells are never stored, so every comparison here uses stored numbers only.
    shipped = {
        kind: figures_fingerprint(kind, points) for kind, points in SHIPPED_SAMPLE_POINTS.items()
    }
    figures = {
        b.id: figures_fingerprint(b.kind, _points(by_source.get(b.source_id, [])))
        for b in data.batches
    }
    in_samples = [b for b in data.batches if data.projects[b.project_id].is_sample]

    for batch in data.batches:
        metrics = by_source.get(batch.source_id, [])
        if not metrics:
            continue
        add = collector.add
        if batch.kind is MetricKind.SEARCH_VOLUME:
            if _TRENDS_EXPORT_NAME.search(batch.file_name):
                problem = f"search volume from a file named like a Trends export: {batch.file_name}"
                add(Level.REVIEW, Category.METRIC, problem, batch.source_id, metrics)
            values = [m.value for m in metrics]
            if len(values) >= 3 and max(values) == 100:
                problem = (
                    "volumes all 0 to 100 with a highest of 100, like an index (proves nothing)"
                )
                add(Level.WEAK_HINT, Category.METRIC, problem, batch.source_id, metrics)
        if data.projects[batch.project_id].is_sample:
            continue

        def flag(level: Level, problem: str, records: list[AuditMetric], source: int) -> None:
            collector.add(level, Category.SYNTHETIC, problem, source, records)

        if figures[batch.id] == shipped[batch.kind]:
            problem = "real project holds the shipped synthetic sample figures"
            flag(Level.LIKELY_WRONG, problem, metrics, batch.source_id)
            continue
        matches = [s for s in in_samples if figures[s.id] == figures[batch.id]]
        identified = [
            s
            for s in matches
            if IDENTIFYING_REASONS & set(s.synthetic_reasons) or figures[s.id] == shipped[s.kind]
        ]
        if identified:
            ids = ", ".join(str(s.id) for s in identified)
            problem = f"same stored figures as sample batch {ids}, identified as synthetic"
            flag(Level.LIKELY_WRONG, problem, metrics, batch.source_id)
        elif matches:
            ids = ", ".join(str(s.id) for s in matches)
            reason = (
                f"override recorded: {batch.override_reason}"
                if batch.override_reason
                else "no override recorded"
            )
            problem = f"same stored figures as sample-project batch {ids} ({reason})"
            flag(Level.REVIEW, problem, metrics, batch.source_id)
        sample_values = {p for p in SHIPPED_SAMPLE_POINTS[batch.kind] if p.value}
        copied = [m for m in metrics if sample_values & set(_points([m]))]
        if copied:
            problem = "some figures are identical to shipped sample figures (edited copy?)"
            flag(Level.REVIEW, problem, copied, batch.source_id)


def _check_sources(collector: _Collector) -> None:
    data = collector.data
    for source in data.sources.values():
        if data.projects[source.project_id].is_sample:
            continue
        records = [m for m in data.metrics if m.source_id == source.id]
        if source.flagged_synthetic:
            collector.add(
                Level.LIKELY_WRONG,
                Category.SYNTHETIC,
                "source flagged synthetic inside a real project",
                source.id,
                records,
            )
        elif any(
            _SYNTHETIC_WORDS.search(text or "")
            for text in (source.title, source.publisher, source.reference)
        ):
            collector.add(
                Level.REVIEW,
                Category.SYNTHETIC,
                "source description mentions synthetic or sample data",
                source.id,
                records,
            )


def audit(data: AuditData) -> tuple[Finding, ...]:
    collector = _Collector(data)
    _check_classification(collector)
    _check_batches(collector)
    _check_sources(collector)
    return collector.findings()
