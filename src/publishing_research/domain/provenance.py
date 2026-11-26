"""Import provenance: content fingerprints, synthetic content and metric-type conflicts.

None of this can establish where a number really came from. It catches repeated or
known content, and descriptions that contradict the chosen metric type.
Migration 0003 enforces the same rules in SQLite for new rows.

Two fingerprints are taken from the *parsed* data, so bytes, line endings, padding,
quoting, blank lines, column order and row order do not affect them:

- figures: metric type, keyword, country, period and value of every point. It
  answers "are these the same numbers?" and guards against synthetic data.
- content: the figures plus each point's classification and method note. It answers
  "is this the same data?" and detects duplicate imports.

The Trends "Category:" line is not part of either fingerprint.
"""

import hashlib
import json
import re
import unicodedata
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import date

from publishing_research.domain.enums import EvidenceClassification, MetricKind
from publishing_research.domain.imports import ParsedImport
from publishing_research.domain.keyword import keyword_key

FINGERPRINT_VERSION = 1

# Figures fingerprints of the synthetic CSV files shipped in data/samples. They are
# listed here (and in migration 0003) so the files are recognised without their
# marker line. A test compares this set with the files.
SHIPPED_SAMPLE_FINGERPRINTS: frozenset[str] = frozenset(
    {
        # sample_keyword_metrics.csv
        "f73926bf3ec302145843853a049fbe806c4e0d43f1b38c209cd87aafa0422b76",
        # sample_google_trends.csv
        "5fb9ed0bd605df5017d27197e5376f50636d2a90fdc0518eba21a01bdfdc5345",
    }
)


def _sample(key: str, start: str, end: str, value: int) -> "DataPoint":
    return DataPoint(key, "US", date.fromisoformat(start), date.fromisoformat(end), value)


_SEARCH_VOLUME_NAME = "search_volume"
_SEARCH_VOLUME_UNIT = "searches_per_month"
_SEPARATORS = re.compile(r"[\s\-_]+")


@dataclass(frozen=True)
class DataPoint:
    """One cell of imported data. `value` is None for a Trends "<1"."""

    keyword_key: str
    country: str
    period_start: date
    period_end: date
    value: int | None
    classification: str = ""
    method_note: str = ""


def _text(value: str) -> str:
    return " ".join(unicodedata.normalize("NFC", value).split())


def _fingerprint(metric_kind: MetricKind, points: Iterable[DataPoint], *, labels: bool) -> str:
    rows = sorted(
        json.dumps(
            [
                point.keyword_key,
                point.country,
                point.period_start.isoformat(),
                point.period_end.isoformat(),
                "<1" if point.value is None else point.value,
                # Trends labels are fixed text written by the application, not data.
                *(
                    [point.classification, _text(point.method_note)]
                    if labels and metric_kind is MetricKind.SEARCH_VOLUME
                    else []
                ),
            ],
            ensure_ascii=False,
        )
        for point in points
    )
    payload = json.dumps([FINGERPRINT_VERSION, metric_kind.value, rows], ensure_ascii=False)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def figures_fingerprint(metric_kind: MetricKind, points: Iterable[DataPoint]) -> str:
    return _fingerprint(metric_kind, points, labels=False)


def content_fingerprint(metric_kind: MetricKind, points: Iterable[DataPoint]) -> str:
    return _fingerprint(metric_kind, points, labels=True)


# The numbers in the shipped sample files ("<1" cells left out, as they are never
# stored). The audit uses them to find sample figures in old records. A test
# compares them with the files.
SHIPPED_SAMPLE_POINTS: Mapping[MetricKind, tuple[DataPoint, ...]] = {
    MetricKind.SEARCH_VOLUME: tuple(
        _sample(key, "2025-01-01", "2025-12-31", value)
        for key, value in (
            ("ocean coloring book", 11),
            ("ocean animals coloring book", 22),
            ("invented test keyword", 0),
        )
    ),
    MetricKind.RELATIVE_INTEREST: (
        _sample("ocean coloring book", "2025-01-05", "2025-01-11", 11),
        _sample("ocean coloring book", "2025-01-12", "2025-01-18", 22),
        _sample("sea animals coloring book", "2025-01-12", "2025-01-18", 0),
        _sample("ocean coloring book", "2025-01-19", "2025-01-25", 33),
    ),
}


def points_of(parsed: ParsedImport, country: str) -> list[DataPoint]:
    """Everything a parsed file said, "<1" cells included. `country` is the source's."""
    stored = [
        DataPoint(
            keyword_key(row.keyword),
            row.country,
            row.period_start,
            row.period_end,
            row.value,
            row.classification.value,
            row.method_note or "",
        )
        for row in parsed.measurements
    ]
    reported = EvidenceClassification.REPORTED.value
    return stored + [
        DataPoint(keyword_key(keyword), country, start, end, None, reported)
        for keyword, start, end in parsed.unstored
    ]


def mentions_google_trends(text: str | None) -> bool:
    """Whether wording names Google Trends. It says nothing about unnamed origins."""
    if not text:
        return False
    folded = unicodedata.normalize("NFKC", text).casefold()
    return "trends.google." in folded or "googletrend" in _SEPARATORS.sub("", folded)


def google_trends_conflict(fields: Mapping[str, str | None]) -> str | None:
    """The first field whose wording contradicts a search_volume metric type."""
    return next((name for name, text in fields.items() if mentions_google_trends(text)), None)


def is_search_volume_claim(metric_name: str | None, metric_unit: str | None) -> bool:
    name = _SEPARATORS.sub("_", (metric_name or "").casefold())
    return name == _SEARCH_VOLUME_NAME or (metric_unit or "").casefold() == _SEARCH_VOLUME_UNIT


def conflict_message(field: str) -> str:
    return (
        f"{field} mentions Google Trends, which conflicts with the metric type search_volume. "
        "Google Trends figures are relative interest, never search volume; import a Trends "
        "export with 'import trends'. If these figures really are search volumes, the mention "
        "has to be removed."
    )
