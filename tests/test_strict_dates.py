"""New input takes only YYYY-MM-DD or a real date. Pydantic alone is more lenient."""

from datetime import UTC, date, datetime
from typing import Any

import pytest
from pydantic import ValidationError

from publishing_research.domain.evidence import EvidenceCreate, SourceCreate
from tests.factories import evidence_data, source_data

# Pydantic would read numbers, and the string "0", as Unix timestamps.
BAD_DATES: list[Any] = [
    "0",
    "1700000000",
    "20260115",
    "2026-01-15T00:00:00",
    "15/01/2026",
    "2026-02-30",
    0,
    1700006400,
    1700006400.0,
    datetime(2026, 1, 15, tzinfo=UTC),
    True,
]


@pytest.mark.parametrize("value", BAD_DATES)
def test_collection_date_is_strict(value: Any) -> None:
    with pytest.raises(ValidationError, match="collected_on"):
        SourceCreate.model_validate(source_data(collected_on=value))


@pytest.mark.parametrize("field", ["period_start", "period_end"])
@pytest.mark.parametrize("value", BAD_DATES)
def test_evidence_periods_are_strict(field: str, value: Any) -> None:
    with pytest.raises(ValidationError, match=field):
        EvidenceCreate.model_validate(evidence_data(**{field: value}))


@pytest.mark.parametrize("value", ["2026-01-15", " 2026-01-15 ", date(2026, 1, 15)])
def test_real_dates_are_accepted(value: Any) -> None:
    source = SourceCreate.model_validate(source_data(collected_on=value))
    assert source.collected_on == date(2026, 1, 15)
    record = EvidenceCreate.model_validate(evidence_data(period_start=value, period_end=None))
    assert (record.period_start, record.period_end) == (date(2026, 1, 15), None)
