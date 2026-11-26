from datetime import date
from pathlib import Path
from typing import Any

import pytest

from publishing_research.db.database import Database
from publishing_research.domain.enums import MetricKind, SourceType
from publishing_research.domain.evidence import EvidenceCreate, SourceCreate
from publishing_research.domain.imports import ImportSummary
from publishing_research.domain.keyword import SupportStatus
from publishing_research.errors import DatabaseError, ImportRejectedError, InputError
from publishing_research.providers.google_trends import geography_code
from publishing_research.services.evidence import EvidenceService
from publishing_research.services.imports import ImportService
from publishing_research.services.keywords import KeywordService
from publishing_research.services.samples import load_samples
from tests.conftest import SAMPLE_FILE
from tests.factories import evidence_data, source_data
from tests.helpers import SAMPLE_TRENDS, TRENDS, details, dump, make_project, write_file


def run_import(database: Database, project_id: int, path: Path, **source: Any) -> ImportSummary:
    return ImportService(database).import_google_trends(project_id, path, details=details(**source))


def export(rows: str, header: str = "Week,first: (United States)") -> str:
    return f"{header}\n{rows}\n"


def test_multiple_keywords_are_stored_as_relative_interest(
    tmp_path: Path, database: Database
) -> None:
    project = make_project(database)
    summary = run_import(
        database,
        project.id,
        write_file(tmp_path, TRENDS, "multiTimeline.csv"),
        url="https://trends.google.com/trends/explore?q=first,second",
        reference="Downloaded by me",
    )
    # first: 40 and 100; second: 0 (the "<1" is not a number and is not stored)
    assert (summary.batch.evidence_created, summary.batch.values_skipped) == (3, 1)
    assert summary.keywords_in_file == 2
    assert (summary.period_start, summary.period_end) == (date(2025, 1, 5), date(2025, 1, 18))
    assert "NOT search volume" in summary.notes[0]

    [source] = EvidenceService(database).list_sources(project.id)
    assert source.source_type is SourceType.GOOGLE_TRENDS_EXPORT
    assert source.country == "US"
    assert source.url is not None
    assert source.reference is not None
    assert "Downloaded by me" in source.reference
    assert "multiTimeline.csv" in source.reference
    assert "Category: All categories" in source.reference

    records = EvidenceService(database).list_evidence(project.id)
    assert [e.metric_value for e in records] == [40, 100, 0]
    for item in records:
        assert (item.metric_name, item.metric_unit) == ("relative_interest", "index_0_100")
        assert item.classification == "reported"
        assert item.country == "US"
        assert "not search volume" in (item.method_note or "")
        assert "relative interest" in item.excerpt

    by_text = {r.keyword.text: r for r in KeywordService(database).list_keywords(project.id)}
    assert by_text["first"].status is SupportStatus.SUPPORTED
    assert by_text["second"].status is SupportStatus.UNVERIFIED  # only zero and <1
    kinds = {m.metric_kind for r in by_text.values() for m in r.metrics}
    assert kinds == {MetricKind.RELATIVE_INTEREST}


@pytest.mark.parametrize(
    ("granularity", "values", "periods"),
    [
        ("Day", "2025-03-01,1\n2025-03-02,2", [("03-01", "03-01"), ("03-02", "03-02")]),
        ("Week", "2025-03-02,1\n2025-03-16,2", [("03-02", "03-08"), ("03-16", "03-22")]),
        ("Month", "2025-02,1\n2025-03,2", [("02-01", "02-28"), ("03-01", "03-31")]),
    ],
)
def test_time_periods(
    tmp_path: Path, database: Database, granularity: str, values: str, periods: list[Any]
) -> None:
    project = make_project(database)
    content = export(values, f"{granularity},first: (United States)")
    run_import(database, project.id, write_file(tmp_path, content))
    stored = EvidenceService(database).list_evidence(project.id)
    assert [(str(e.period_start)[5:], str(e.period_end)[5:]) for e in stored] == periods


def test_quoted_terms_and_bom_and_crlf(tmp_path: Path, database: Database) -> None:
    project = make_project(database)
    content = '﻿Category: All categories\r\n\r\n"Week","a, b: c: (United States)"\r\n'
    run_import(database, project.id, write_file(tmp_path, content + '"2025-01-05","7"\r\n'))
    texts = {r.keyword.text for r in KeywordService(database).list_keywords(project.id)}
    assert "a, b: c" in texts


@pytest.mark.parametrize(
    ("label", "code"),
    [
        ("United States", "US"),
        ("united kingdom", "GB"),
        ("Worldwide", "WW"),
        ("South Korea", "KR"),
        ("Türkiye", "TR"),
        ("Turkey", "TR"),
        ("India", "IN"),
        ("California", None),
        ("Estados Unidos", None),
        ("US", None),
    ],
)
def test_geography_labels(label: str, code: str | None) -> None:
    assert geography_code(label) == code


def test_worldwide_export(tmp_path: Path, database: Database) -> None:
    project = make_project(database, target_country="WW")
    content = export("2025-01-05,9", "Week,first: (Worldwide)")
    summary = run_import(database, project.id, write_file(tmp_path, content), country="WW")
    assert summary.countries == ("WW",)


@pytest.mark.parametrize(
    ("content", "message"),
    [
        (export("2025-01-05,1", "Week,first: (United Kingdom)"), "geography is GB"),
        (export("2025-01-05,1", "Week,first: (California)"), "not a recognised country"),
        (export("2025-01-05,1", "Week,first"), "search term: \\(Country\\)"),
        (export("2025-01-05", "Week"), "no search term column"),
        (
            export("2025-01-05,1,2", "Week,first: (United States),FIRST: (United States)"),
            "more than one column",
        ),
        (export("2025-01-05,1", f"Week,{'x' * 101}: (United States)"), "printable characters"),
        (export("2025-01-05,1", "Time,first: (United States)"), "not a recognised Google Trends"),
        ("TOP\nocean,100\n", "not a recognised Google Trends"),
        ("keyword,search_volume\nx,1\n", "not a recognised Google Trends"),
        ("Some other line\n" + TRENDS, "not a recognised Google Trends"),
    ],
)
def test_unrecognised_or_mismatched_exports_are_rejected(
    tmp_path: Path, database: Database, content: str, message: str
) -> None:
    project = make_project(database)
    before = dump(database)
    with pytest.raises(ImportRejectedError, match=message):
        run_import(database, project.id, write_file(tmp_path, content))
    assert dump(database) == before


@pytest.mark.parametrize(
    ("rows", "column", "message"),
    [
        ("2025-01-12,101", "first: (United States)", "0 to 100"),
        ("2025-01-12,-1", "first: (United States)", "0 to 100"),
        ("2025-01-12,4.5", "first: (United States)", "0 to 100"),
        ("2025-01-12,007", "first: (United States)", "0 to 100"),
        ("2025-01-12,", "first: (United States)", "0 to 100"),
        ("2025-01-12,<2", "first: (United States)", "0 to 100"),
        ("2025-01-12,12000", "first: (United States)", "0 to 100"),
        ("12/01/2025,1", "Week", "YYYY-MM-DD"),
        ("2025-01-05,1", "Week", "without repeats"),
        ("2024-12-29,1", "Week", "without repeats"),
        ("2025-01-13,1", "Week", "whole weeks"),
        ("2026-01-18,1", "Week", "after the collection date"),
    ],
)
def test_bad_rows_reject_the_whole_file(
    tmp_path: Path, database: Database, rows: str, column: str, message: str
) -> None:
    project = make_project(database)
    content = "Category: All categories\n\n" + export(f"2025-01-05,50\n{rows}")
    before = dump(database)
    with pytest.raises(ImportRejectedError) as caught:
        run_import(database, project.id, write_file(tmp_path, content))
    [error] = caught.value.errors
    assert (error.row, error.column) == (5, column)  # spreadsheet row, preamble included
    assert message in error.message
    assert dump(database) == before


def test_month_format_is_checked(tmp_path: Path, database: Database) -> None:
    project = make_project(database)
    content = export("2025-01-01,5", "Month,first: (United States)")
    with pytest.raises(ImportRejectedError, match="YYYY-MM"):
        run_import(database, project.id, write_file(tmp_path, content))


def test_a_file_without_numbers_is_rejected(tmp_path: Path, database: Database) -> None:
    project = make_project(database)
    with pytest.raises(ImportRejectedError, match="no numeric values"):
        run_import(database, project.id, write_file(tmp_path, export("2025-01-05,<1")))


def test_value_limit_and_error_cap(
    tmp_path: Path, database: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = make_project(database)
    monkeypatch.setattr("publishing_research.providers.google_trends.MAX_MEASUREMENTS", 1)
    with pytest.raises(ImportRejectedError, match="more than 1 values"):
        run_import(database, project.id, write_file(tmp_path, TRENDS))
    monkeypatch.setattr("publishing_research.providers.google_trends.MAX_ROW_ERRORS", 2)
    content = export("bad,1\nbad,1\nbad,1")
    with pytest.raises(ImportRejectedError) as caught:
        run_import(database, project.id, write_file(tmp_path, content))
    assert len(caught.value.errors) == 2


def test_duplicate_trends_export(tmp_path: Path, database: Database) -> None:
    from publishing_research.errors import DuplicateError

    project = make_project(database)
    path = write_file(tmp_path, TRENDS)
    run_import(database, project.id, path)
    with pytest.raises(DuplicateError):
        run_import(database, project.id, path)


def test_shipped_sample_export_only_loads_into_sample_projects(database: Database) -> None:
    load_samples(database, SAMPLE_FILE)
    summary = run_import(database, 1, SAMPLE_TRENDS)
    assert summary.batch.evidence_created == 4
    real = make_project(database)
    with pytest.raises(InputError, match="sample project"):
        run_import(database, real.id, SAMPLE_TRENDS)


@pytest.mark.parametrize(
    "source",
    [
        {"source_type": "google_trends_export", "url": None, "reference": "file"},
        {"source_type": "web_page", "url": "https://trends.google.com/trends/explore"},
        {"source_type": "data_provider", "reference": "copied from trends.google.de"},
    ],
)
@pytest.mark.parametrize(
    ("name", "unit", "value"),
    [
        ("search_volume", "searches_per_month", 50),
        ("relative_interest", "searches_per_month", 50),
        ("relative_interest", "index_0_100", 101),
        ("popularity", "index_0_100", 50),
    ],
)
def test_manual_evidence_cannot_turn_trends_into_anything_else(
    database: Database,
    source: dict[str, Any],
    name: str,
    unit: str,
    value: int,
) -> None:
    project = make_project(database)
    service = EvidenceService(database)
    stored = service.add_source(project.id, SourceCreate.model_validate(source_data(**source)))
    data = EvidenceCreate.model_validate(
        evidence_data(stored.id, metric_name=name, metric_unit=unit, metric_value=value)
    )
    with pytest.raises(InputError, match=r"It is not search volume\."):
        service.add_evidence(data)
    # The database refuses it too, if application checks are skipped.
    with (
        pytest.raises(DatabaseError, match="relative_interest"),
        database.transaction(write=True) as connection,
    ):
        connection.execute(
            "INSERT INTO evidence (source_id, classification, excerpt, metric_name,"
            " metric_value, metric_unit, country, created_at)"
            " VALUES (?, 'observed', 'x', ?, ?, ?, 'US', 'now')",
            (stored.id, name, value, unit),
        )
    assert service.list_evidence(project.id) == []


def test_manual_trends_relative_interest_does_not_support_keywords(database: Database) -> None:
    """Only a linked metric counts, and only importers link metrics."""
    project = make_project(database)
    KeywordService(database).research(project.id)
    service = EvidenceService(database)
    source = service.add_source(
        project.id,
        SourceCreate.model_validate(
            source_data(source_type="google_trends_export", url=None, reference="file")
        ),
    )
    service.add_evidence(
        EvidenceCreate.model_validate(
            evidence_data(
                source.id,
                metric_name="relative_interest",
                metric_unit="index_0_100",
                metric_value=80,
                excerpt="first scored 80",
            )
        )
    )
    statuses = {r.status for r in KeywordService(database).list_keywords(project.id)}
    assert statuses == {SupportStatus.UNVERIFIED}
