"""What counts as a valid keyword measurement.

Google Trends reports relative interest on a 0-100 scale. It is not a number of
searches, and these rules stop it being recorded as one. Migration 0002 enforces
the same rules in SQLite.
"""

from publishing_research.domain.enums import MetricKind, SourceType
from publishing_research.domain.evidence import EvidenceBase, SourceBase

METRIC_UNITS: dict[MetricKind, str] = {
    MetricKind.SEARCH_VOLUME: "searches_per_month",
    MetricKind.RELATIVE_INTEREST: "index_0_100",
}

# Who can plausibly report a search volume. An observation, a survey or customer
# feedback cannot measure it.
SEARCH_VOLUME_SOURCE_TYPES: tuple[SourceType, ...] = (
    SourceType.DATA_PROVIDER,
    SourceType.AUTHORISED_API,
    SourceType.PUBLIC_REPORT,
    SourceType.WEB_PAGE,
)

_TRENDS_HOST = "trends.google."


def is_google_trends_source(source: SourceBase) -> bool:
    return source.source_type is SourceType.GOOGLE_TRENDS_EXPORT or any(
        _TRENDS_HOST in (text or "").lower() for text in (source.url, source.reference)
    )


def _is_relative_interest(evidence: EvidenceBase) -> bool:
    return (
        evidence.metric_name == MetricKind.RELATIVE_INTEREST.value
        and evidence.metric_unit == METRIC_UNITS[MetricKind.RELATIVE_INTEREST]
        and evidence.metric_value is not None
        and 0 <= evidence.metric_value <= 100
    )


def trends_evidence_problem(source: SourceBase, evidence: EvidenceBase) -> str | None:
    """Why this evidence cannot be added to this source, or None."""
    if evidence.metric_name is None or not is_google_trends_source(source):
        return None
    if _is_relative_interest(evidence):
        return None
    return (
        "a Google Trends source can only hold relative_interest in index_0_100, from 0 to 100. "
        "It is not search volume."
    )


def metric_link_problem(source: SourceBase, evidence: EvidenceBase, kind: MetricKind) -> str | None:
    """Why this evidence cannot count as a keyword metric of this kind, or None."""
    if evidence.metric_name != kind.value or evidence.metric_value is None:
        return f"the evidence does not hold a {kind.value} measurement"
    if evidence.metric_unit != METRIC_UNITS[kind]:
        return f"{kind.value} must use the unit {METRIC_UNITS[kind]}"
    if kind is MetricKind.RELATIVE_INTEREST:
        if source.source_type is not SourceType.GOOGLE_TRENDS_EXPORT:
            return "relative_interest must come from a google_trends_export source"
        return None if _is_relative_interest(evidence) else "relative_interest must be 0 to 100"
    if is_google_trends_source(source):
        return "Google Trends data can never be used as search volume"
    if source.source_type not in SEARCH_VOLUME_SOURCE_TYPES:
        return f"a {source.source_type.value} source cannot report search volume"
    if evidence.metric_value < 0 or not evidence.metric_value.is_integer():
        return "search_volume must be a whole number of zero or more"
    return None
