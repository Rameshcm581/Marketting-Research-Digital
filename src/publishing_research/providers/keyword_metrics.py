"""Parser for the keyword search-volume CSV format."""

import re
from datetime import date
from typing import Annotated, Any, Literal

from pydantic import Field, ValidationError, ValidationInfo, field_validator

from publishing_research.domain.base import (
    BLANK_TO_NONE,
    SINGLE_LINE,
    TEXT_BLOCK,
    CountryCode,
    DomainModel,
    length,
    parse_iso_date,
)
from publishing_research.domain.enums import EvidenceClassification, MetricKind
from publishing_research.domain.imports import MetricRow, ParsedImport
from publishing_research.domain.keyword import keyword_key
from publishing_research.domain.project import MAX_KEYWORD_LENGTH
from publishing_research.errors import ImportRejectedError, RowError
from publishing_research.providers.csv_table import MAX_ROW_ERRORS, Table, reject

REQUIRED_COLUMNS = ("keyword", "search_volume", "country", "period_start", "period_end")
OPTIONAL_COLUMNS = ("classification", "method_note")
MAX_SEARCH_VOLUME = 10_000_000_000

_WHOLE_NUMBER = re.compile(r"[0-9]+")


class _Row(DomainModel):
    keyword: Annotated[str, SINGLE_LINE, length(MAX_KEYWORD_LENGTH)]
    search_volume: int = Field(ge=0, le=MAX_SEARCH_VOLUME)
    country: CountryCode
    period_start: date
    period_end: date
    # A figure from a tool is a third party's claim, never our own observation.
    classification: Literal["reported", "estimate"] = "reported"
    method_note: Annotated[Annotated[str, TEXT_BLOCK, length(1000)] | None, BLANK_TO_NONE] = None

    @field_validator("search_volume", mode="before")
    @classmethod
    def _whole_number(cls, value: str) -> int:
        if not _WHOLE_NUMBER.fullmatch(value):
            raise ValueError(
                "must be a whole number using digits only (no commas, decimals or ranges)"
            )
        return int(value)

    @field_validator("classification", mode="before")
    @classmethod
    def _default_classification(cls, value: str) -> str:
        return value.lower() or "reported"

    @field_validator("period_start", "period_end", mode="before")
    @classmethod
    def _iso_dates(cls, value: str) -> date:
        return parse_iso_date(value)

    @field_validator("period_end")
    @classmethod
    def _period_is_possible(cls, end: date, info: ValidationInfo) -> date:
        start = info.data.get("period_start")
        if start is not None and end < start:
            raise ValueError("cannot be before period_start")
        if end > info.context["collected_on"]:  # type: ignore[index]
            raise ValueError("cannot be after the collection date")
        return end


def _column_positions(table: Table) -> dict[str, int]:
    names = [name.lower() for name in table.header]
    known = (*REQUIRED_COLUMNS, *OPTIONAL_COLUMNS)
    problems = [f"missing column '{name}'" for name in REQUIRED_COLUMNS if name not in names]
    problems += [f"unknown column '{name}'" for name in sorted(set(names) - set(known))]
    problems += [f"duplicate column '{n}'" for n in sorted(set(names)) if names.count(n) > 1]
    if problems:
        raise ImportRejectedError([RowError(p, table.header_row) for p in problems])
    return {name: position for position, name in enumerate(names)}


def _row_errors(error: ValidationError, row: int) -> list[RowError]:
    return [
        RowError(
            str(item["msg"]).removeprefix("Value error, "),
            row,
            str(item["loc"][0]) if item["loc"] else None,
        )
        for item in error.errors(include_url=False, include_input=False)
    ]


def parse_keyword_metrics(table: Table, *, collected_on: date) -> ParsedImport:
    """Validate every row. Any error rejects the whole file."""
    positions = _column_positions(table)
    errors: list[RowError] = []
    measurements: list[MetricRow] = []
    seen: dict[tuple[str, str, date, date], int] = {}

    for line in table.rows:
        if len(errors) >= MAX_ROW_ERRORS:
            break
        values: dict[str, Any] = {name: line.values[index] for name, index in positions.items()}
        try:
            row = _Row.model_validate(values, context={"collected_on": collected_on})
        except ValidationError as exc:
            errors += _row_errors(exc, line.number)
            continue
        if row.classification == "estimate" and row.method_note is None:
            errors.append(RowError("is required for an estimate", line.number, "method_note"))
            continue
        identity = (keyword_key(row.keyword), row.country, row.period_start, row.period_end)
        if identity in seen:
            message = f"repeats the keyword, country and period of row {seen[identity]}"
            errors.append(RowError(message, line.number, "keyword"))
            continue
        seen[identity] = line.number
        measurements.append(
            MetricRow(
                row=line.number,
                keyword=row.keyword,
                metric_kind=MetricKind.SEARCH_VOLUME,
                value=row.search_volume,
                country=row.country,
                period_start=row.period_start,
                period_end=row.period_end,
                classification=EvidenceClassification(row.classification),
                method_note=row.method_note,
                excerpt=(
                    f"CSV row {line.number}: '{row.keyword}' search volume "
                    f"{row.search_volume} per month ({row.country}), "
                    f"{row.period_start} to {row.period_end}"
                ),
            )
        )
    if errors:
        raise ImportRejectedError(errors)
    if not measurements:
        raise reject("the file has no data rows")
    zeros = sum(m.value == 0 for m in measurements)
    notes = [
        "Search volumes are figures reported by the source you named. Third-party "
        "volumes are usually estimates."
    ]
    if zeros:
        notes.append(f"{zeros} value(s) are 0. Zero does not make a keyword supported by data.")
    return ParsedImport(tuple(measurements), data_rows=len(table.rows), notes=tuple(notes))
