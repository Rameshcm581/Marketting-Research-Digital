"""Provenance models: where information came from and what it showed.

Checks that depend on current rules or the current date apply only to new input
(`SourceCreate`). Stored records stay readable if those rules later change; the
LLM policy re-checks them at the point of use.
"""

import re
from datetime import date, datetime
from typing import Annotated, Any, Self

from pydantic import (
    AfterValidator,
    Field,
    HttpUrl,
    TypeAdapter,
    ValidationInfo,
    field_validator,
    model_validator,
)

from publishing_research.domain.base import (
    BLANK_TO_NONE,
    SINGLE_LINE,
    TEXT_BLOCK,
    CountryCode,
    DomainModel,
    length,
    require_iso_date,
)
from publishing_research.domain.enums import (
    CollectionMethod,
    EvidenceClassification,
    LlmUsePermission,
    SourceType,
)
from publishing_research.domain.marketplace import (
    is_marketplace_host,
    source_marketplace_signal,
)

_URL_ADAPTER = TypeAdapter(HttpUrl)
_HTTP_PREFIX = re.compile(r"https?://", re.IGNORECASE)


def url_host(url: str) -> str:
    """Host as a browser would interpret it (lower case, percent-decoding applied)."""
    return _URL_ADAPTER.validate_python(url).host or ""


def _check_url(value: str) -> str:
    if len(value) > 2000:
        raise ValueError("must be at most 2000 characters")
    if not _HTTP_PREFIX.match(value) or any(char.isspace() for char in value):
        raise ValueError("must be a full http:// or https:// address without spaces")
    parsed = _URL_ADAPTER.validate_python(value)
    if parsed.username or parsed.password:
        raise ValueError("must not contain a username or password")
    return value


Url = Annotated[str, AfterValidator(_check_url)]
OptionalLine300 = Annotated[Annotated[str, SINGLE_LINE, length(300)] | None, BLANK_TO_NONE]
OptionalNote = Annotated[Annotated[str, TEXT_BLOCK, length(1000)] | None, BLANK_TO_NONE]


def marketplace_signal(
    *, url: str | None, title: str | None, reference: str | None, publisher: str | None
) -> str | None:
    """Why these source fields show marketplace content, or None."""
    # The host as a browser reads it catches encodings that plain text matching might not.
    if url is not None and is_marketplace_host(url_host(url)):
        return f"the URL has a marketplace link ({url_host(url)})"
    return source_marketplace_signal(url=url, title=title, reference=reference, publisher=publisher)


class SourceBase(DomainModel):
    source_type: SourceType
    title: Annotated[str, SINGLE_LINE, length(300)]
    url: Annotated[Url | None, BLANK_TO_NONE] = None
    reference: OptionalNote = None
    publisher: OptionalLine300 = None
    collected_on: date
    country: CountryCode
    collection_method: CollectionMethod = CollectionMethod.MANUAL_ENTRY
    llm_use_permission: LlmUsePermission = LlmUsePermission.UNKNOWN
    llm_permission_basis: OptionalNote = None
    is_marketplace_content: bool = False
    is_synthetic: bool = False

    @model_validator(mode="after")
    def _check_traceability(self) -> Self:
        if self.url is None and self.reference is None:
            raise ValueError("a source needs a url or a written reference")
        if self.source_type is SourceType.WEB_PAGE and self.url is None:
            raise ValueError("a web_page source needs a url")
        if self.llm_use_permission is LlmUsePermission.ALLOWED and not self.llm_permission_basis:
            raise ValueError("llm_permission_basis is required when LLM use is allowed")
        if self.is_synthetic != (self.collection_method is CollectionMethod.SAMPLE_DATA):
            raise ValueError("synthetic sources, and only those, use collection_method sample_data")
        return self


def _signal_in(values: dict[str, Any]) -> str | None:
    return marketplace_signal(
        url=values.get("url"),
        title=values.get("title"),
        reference=values.get("reference"),
        publisher=values.get("publisher"),
    )


class SourceCreate(SourceBase):
    """New source input."""

    # validate_default makes marketplace detection run even when the caller omits the flag.
    is_marketplace_content: bool = Field(default=False, validate_default=True)

    @field_validator("collected_on", mode="before")
    @classmethod
    def _iso_collection_date(cls, value: Any) -> Any:
        return require_iso_date(value)

    @field_validator("collected_on")
    @classmethod
    def _not_in_the_future(cls, value: date) -> date:
        if value > date.today():  # noqa: DTZ011 - the user's local calendar date is intended
            raise ValueError("collection date cannot be in the future")
        return value

    @field_validator("is_marketplace_content")
    @classmethod
    def _detect_marketplace(cls, value: bool, info: ValidationInfo) -> bool:
        return value or _signal_in(info.data) is not None

    @model_validator(mode="after")
    def _marketplace_cannot_be_allowed(self) -> Self:
        if self.is_marketplace_content and self.llm_use_permission is LlmUsePermission.ALLOWED:
            found = _signal_in(self.__dict__)
            detail = f": {found}" if found else ""
            raise ValueError(f"marketplace content cannot be marked as allowed for LLM use{detail}")
        return self


class Source(SourceBase):
    """A stored source."""

    id: int = Field(gt=0)
    project_id: int = Field(gt=0)
    created_at: datetime


class EvidenceBase(DomainModel):
    source_id: int = Field(gt=0)
    classification: EvidenceClassification
    excerpt: Annotated[str, TEXT_BLOCK, length(4000)]
    metric_name: Annotated[Annotated[str, SINGLE_LINE, length(120)] | None, BLANK_TO_NONE] = None
    metric_value: float | None = Field(default=None, allow_inf_nan=False)
    metric_unit: Annotated[Annotated[str, SINGLE_LINE, length(60)] | None, BLANK_TO_NONE] = None
    method_note: OptionalNote = None
    period_start: date | None = None
    period_end: date | None = None

    @field_validator("metric_value", mode="before")
    @classmethod
    def _reject_boolean_metric(cls, value: Any) -> Any:
        if isinstance(value, bool):
            raise ValueError("must be a number, not true or false")
        return value

    @model_validator(mode="after")
    def _check_consistency(self) -> Self:
        metric = (self.metric_name, self.metric_value, self.metric_unit)
        if any(part is None for part in metric) and any(part is not None for part in metric):
            raise ValueError("metric_name, metric_value and metric_unit must be given together")
        if self.classification is EvidenceClassification.ESTIMATE and not self.method_note:
            raise ValueError("an estimate requires a method_note explaining how it was derived")
        if self.period_start and self.period_end and self.period_end < self.period_start:
            raise ValueError("period_end cannot be before period_start")
        return self


class EvidenceCreate(EvidenceBase):
    """New evidence input. `country` defaults to the source's country."""

    country: CountryCode | None = None

    @field_validator("period_start", "period_end", mode="before")
    @classmethod
    def _iso_periods(cls, value: Any) -> Any:
        return require_iso_date(value)


class Evidence(EvidenceBase):
    """A stored evidence record."""

    country: CountryCode
    id: int = Field(gt=0)
    created_at: datetime
