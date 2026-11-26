"""Keyword models and the one rule that decides whether data supports a keyword."""

import unicodedata
from collections.abc import Iterable
from datetime import datetime
from enum import StrEnum
from typing import Annotated, Self

from pydantic import Field, field_validator, model_validator

from publishing_research.domain.base import (
    SINGLE_LINE,
    CountryCode,
    DomainModel,
    length,
    normalise_line,
)
from publishing_research.domain.enums import (
    IdeaType,
    KeywordOrigin,
    KeywordTier,
    MetricKind,
    SearchIntent,
)
from publishing_research.domain.metrics import metric_link_problem
from publishing_research.domain.project import MAX_KEYWORD_LENGTH
from publishing_research.domain.retraction import EvidenceRecord, SourceRecord


def keyword_key(text: str) -> str:
    """Identity of a keyword: spacing, Unicode form and case are ignored."""
    return unicodedata.normalize("NFC", normalise_line(text).casefold())


class KeywordBase(DomainModel):
    text: Annotated[str, SINGLE_LINE, length(MAX_KEYWORD_LENGTH)]
    tier: KeywordTier | None = None
    intent: SearchIntent
    intent_signal: str | None = None  # the word that triggered the intent rule
    origin: KeywordOrigin


class KeywordCreate(KeywordBase):
    @model_validator(mode="after")
    def _check_origin(self) -> Self:
        if self.origin is KeywordOrigin.LLM_GENERATED:
            raise ValueError("LLM-generated keywords are not supported yet")
        if self.origin is not KeywordOrigin.IMPORTED and self.tier is None:
            raise ValueError("only imported keywords may have no tier")
        return self


class Keyword(KeywordBase):
    id: int = Field(gt=0)
    project_id: int = Field(gt=0)
    run_id: int = Field(gt=0)
    normalized_text: str
    created_at: datetime


class SupportStatus(StrEnum):
    """Derived whenever it is needed. It is never stored."""

    SUPPORTED = "Supported by data"
    UNVERIFIED = "Suggestion (unverified)"


class KeywordMetric(DomainModel):
    """A link from a keyword to a measurement, with everything needed to judge it."""

    id: int = Field(gt=0)
    keyword_id: int = Field(gt=0)
    metric_kind: MetricKind
    evidence_record: EvidenceRecord
    source_record: SourceRecord


def supports(keyword: Keyword, metric: KeywordMetric) -> bool:
    """True only for a valid, sourced, unretracted measurement above zero.

    Zero does not count: Google Trends uses 0 where it has too little data, and
    a volume of zero shows no demand. Missing data is not positive evidence.
    """
    evidence = metric.evidence_record.evidence
    source = metric.source_record.source
    return (
        metric.keyword_id == keyword.id
        and evidence.source_id == source.id
        and source.project_id == keyword.project_id
        and metric.evidence_record.is_active
        and metric.source_record.is_active
        and metric_link_problem(source, evidence, metric.metric_kind) is None
        and evidence.metric_value is not None
        and evidence.metric_value > 0
    )


def derive_support_status(keyword: Keyword, metrics: Iterable[KeywordMetric]) -> SupportStatus:
    if any(supports(keyword, metric) for metric in metrics):
        return SupportStatus.SUPPORTED
    return SupportStatus.UNVERIFIED


class KeywordRecord(DomainModel):
    keyword: Keyword
    metrics: tuple[KeywordMetric, ...] = ()

    @property
    def status(self) -> SupportStatus:
        return derive_support_status(self.keyword, self.metrics)

    @property
    def supporting_metrics(self) -> tuple[KeywordMetric, ...]:
        return tuple(metric for metric in self.metrics if supports(self.keyword, metric))


class IdeaBase(DomainModel):
    """A product or seasonal idea. Ideas carry no figures and are always suggestions."""

    idea_type: IdeaType
    title: Annotated[str, SINGLE_LINE, length(200)]
    rationale: Annotated[str, SINGLE_LINE, length(500)]
    origin: KeywordOrigin = KeywordOrigin.RULE_GENERATED
    occasion: str | None = None
    months: tuple[int, ...] | None = None
    country: CountryCode | None = None

    @field_validator("months", mode="before")
    @classmethod
    def _parse_stored_months(cls, value: object) -> object:
        return tuple(int(m) for m in value.split(",")) if isinstance(value, str) else value

    @model_validator(mode="after")
    def _check_shape(self) -> Self:
        seasonal = (self.occasion, self.months, self.country)
        if self.idea_type is IdeaType.SEASONAL_OPPORTUNITY:
            if not all(seasonal):
                raise ValueError("a seasonal idea needs an occasion, months and a country")
            if any(not 1 <= month <= 12 for month in self.months or ()):
                raise ValueError("months must be 1 to 12")
        elif any(part is not None for part in seasonal):
            raise ValueError("only seasonal ideas have an occasion, months or a country")
        return self


class IdeaCreate(IdeaBase):
    @model_validator(mode="after")
    def _rules_only(self) -> Self:
        if self.origin is not KeywordOrigin.RULE_GENERATED:
            raise ValueError("only rule-generated ideas are supported")
        return self


class KeywordIdea(IdeaBase):
    id: int = Field(gt=0)
    project_id: int = Field(gt=0)
    run_id: int = Field(gt=0)
    created_at: datetime
