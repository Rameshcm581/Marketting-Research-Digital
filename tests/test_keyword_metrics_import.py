from pathlib import Path
from typing import Any

import pytest

from publishing_research.db.database import Database
from publishing_research.db.repositories.keywords import KeywordRepository
from publishing_research.domain.enums import (
    CollectionMethod,
    KeywordOrigin,
    LlmUsePermission,
    ResearchAgent,
    RunStatus,
    SourceType,
)
from publishing_research.domain.imports import ImportSummary
from publishing_research.domain.keyword import SupportStatus
from publishing_research.domain.llm_policy import can_send_to_llm
from publishing_research.errors import (
    DatabaseError,
    DuplicateError,
    ImportRejectedError,
    InputError,
    NotFoundError,
)
from publishing_research.services import imports as imports_module
from publishing_research.services.evidence import EvidenceService
from publishing_research.services.imports import ImportService
from publishing_research.services.keywords import KeywordService
from publishing_research.services.projects import ProjectService
from publishing_research.services.samples import load_samples
from tests.conftest import SAMPLE_FILE
from tests.helpers import (
    GOOD_ROW,
    METRICS_HEADER,
    SAMPLE_METRICS,
    details,
    dump,
    make_project,
    metrics_csv,
    write_file,
)


def run_import(
    database: Database,
    project_id: int,
    path: Path,
    source_type: SourceType = SourceType.DATA_PROVIDER,
    **source: Any,
) -> ImportSummary:
    return ImportService(database).import_keyword_metrics(
        project_id, path, source_type=source_type, details=details(**source)
    )


def test_valid_import_saves_traceable_records(tmp_path: Path, database: Database) -> None:
    project = make_project(database)
    path = write_file(
        tmp_path,
        metrics_csv(
            "First,1234567,us,2025-01-01,2025-12-31,,",
            "brand new phrase,5,GB,2025-06-01,2025-06-30,ESTIMATE,Averaged by the tool",
            header=f"{METRICS_HEADER},classification,method_note",
        ),
    )
    summary = run_import(database, project.id, path, reference="Licence 42")

    batch = summary.batch
    assert (batch.data_rows, batch.evidence_created, batch.keywords_created) == (2, 2, 1)
    assert summary.seed_keywords_recorded == 2
    assert summary.keywords_in_file == 2
    assert summary.countries == ("GB", "US")
    assert (str(summary.period_start), str(summary.period_end)) == ("2025-01-01", "2025-12-31")
    assert any("targets US" in note for note in summary.notes)

    [source] = EvidenceService(database).list_sources(project.id)
    assert source.source_type is SourceType.DATA_PROVIDER
    assert source.collection_method is CollectionMethod.FILE_IMPORT
    assert not source.is_synthetic
    assert source.llm_use_permission is LlmUsePermission.UNKNOWN
    assert not can_send_to_llm(source)
    assert source.reference is not None
    assert source.reference.startswith("Licence 42\nImported file 'data.csv'")
    assert batch.checksum in source.reference

    first, second = EvidenceService(database).list_evidence(project.id)
    assert (first.metric_name, first.metric_value, first.metric_unit) == (
        "search_volume",
        1234567,
        "searches_per_month",
    )
    assert first.classification == "reported"
    assert "CSV row 2" in first.excerpt
    assert (second.classification, second.method_note, second.country) == (
        "estimate",
        "Averaged by the tool",
        "GB",
    )

    records = {r.keyword.text: r for r in KeywordService(database).list_keywords(project.id)}
    # "First" matches the user's keyword "first": no duplicate, and the origin is kept.
    assert set(records) == {"first", "second", "brand new phrase"}
    assert records["first"].keyword.origin is KeywordOrigin.USER_ENTERED
    assert records["first"].status is SupportStatus.SUPPORTED
    assert records["second"].status is SupportStatus.UNVERIFIED
    imported = records["brand new phrase"].keyword
    assert (imported.origin, imported.tier) == (KeywordOrigin.IMPORTED, None)

    [run] = KeywordService(database).list_runs(project.id)
    assert (run.agent, run.status) == (ResearchAgent.KEYWORD_METRICS_IMPORT, RunStatus.COMPLETED)
    assert run.parameters["checksum"] == batch.checksum
    assert run.finished_at is not None
    [listed] = ImportService(database).list_imports(project.id)
    assert listed.batch == batch
    assert listed.source_record.source == source


@pytest.mark.parametrize(
    ("header", "message"),
    [
        ("keyword,country,period_start,period_end", "missing column 'search_volume'"),
        (f"{METRICS_HEADER},cpc", "unknown column 'cpc'"),
        (f"{METRICS_HEADER},keyword", "duplicate column 'keyword'"),
        (f"{METRICS_HEADER},KEYWORD", "duplicate column 'keyword'"),
    ],
)
def test_headers_are_validated(
    tmp_path: Path, database: Database, header: str, message: str
) -> None:
    project = make_project(database)
    row = ",".join("x" for _ in header.split(","))
    before = dump(database)
    with pytest.raises(ImportRejectedError, match=message):
        run_import(database, project.id, write_file(tmp_path, f"{header}\n{row}\n"))
    assert dump(database) == before


def test_headers_ignore_case_and_order(tmp_path: Path, database: Database) -> None:
    project = make_project(database)
    content = (
        "Country,KEYWORD,Period_End,period_start,Search_Volume\nUS,x,2025-02-01,2025-01-01,7\n"
    )
    assert run_import(database, project.id, write_file(tmp_path, content)).batch.data_rows == 1


@pytest.mark.parametrize(
    ("row", "column", "message"),
    [
        (",1,US,2025-01-01,2025-12-31", "keyword", "characters"),
        ("x" * 101 + ",1,US,2025-01-01,2025-12-31", "keyword", "characters"),
        ("x,,US,2025-01-01,2025-12-31", "search_volume", "whole number"),
        ("x,-1,US,2025-01-01,2025-12-31", "search_volume", "whole number"),
        ("x,1.5,US,2025-01-01,2025-12-31", "search_volume", "whole number"),
        ("x,1K-10K,US,2025-01-01,2025-12-31", "search_volume", "whole number"),
        ('x,"1,000",US,2025-01-01,2025-12-31', "search_volume", "whole number"),
        ("x,<10,US,2025-01-01,2025-12-31", "search_volume", "whole number"),
        ("x,nan,US,2025-01-01,2025-12-31", "search_volume", "whole number"),
        ("x,99999999999,US,2025-01-01,2025-12-31", "search_volume", "less than or equal"),
        ("x,1,XX,2025-01-01,2025-12-31", "country", "country code"),
        ("x,1,UK,2025-01-01,2025-12-31", "country", "GB"),
        ("x,1,,2025-01-01,2025-12-31", "country", "country code"),
        ("x,1,US,01/02/2025,2025-12-31", "period_start", "YYYY-MM-DD"),
        ("x,1,US,1700000000,2025-12-31", "period_start", "YYYY-MM-DD"),
        ("x,1,US,2025-02-30,2025-12-31", "period_start", "real calendar date"),
        ("x,1,US,2025-01-01,", "period_end", "YYYY-MM-DD"),
        ("x,1,US,2025-02-01,2025-01-01", "period_end", "before period_start"),
        ("x,1,US,2025-01-01,2026-01-16", "period_end", "after the collection date"),
    ],
)
def test_invalid_values_are_reported_by_row_and_column(
    tmp_path: Path, database: Database, row: str, column: str, message: str
) -> None:
    project = make_project(database)
    before = dump(database)
    with pytest.raises(ImportRejectedError) as caught:
        run_import(database, project.id, write_file(tmp_path, metrics_csv(GOOD_ROW, row)))
    [error] = caught.value.errors
    assert (error.row, error.column) == (3, column)
    assert message in error.message
    assert dump(database) == before


@pytest.mark.parametrize(
    ("extra", "message"),
    [
        ("observed,", "classification"),  # a tool figure is not our own observation
        ("guess,", "classification"),
        ("estimate,", "required for an estimate"),
    ],
)
def test_classification_rules(tmp_path: Path, database: Database, extra: str, message: str) -> None:
    project = make_project(database)
    content = metrics_csv(
        f"{GOOD_ROW},{extra}", header=f"{METRICS_HEADER},classification,method_note"
    )
    with pytest.raises(ImportRejectedError, match=message):
        run_import(database, project.id, write_file(tmp_path, content))


def test_all_row_errors_are_collected_in_one_pass(tmp_path: Path, database: Database) -> None:
    project = make_project(database)
    content = metrics_csv(
        GOOD_ROW,
        "a,x,US,2025-01-01,2025-12-31",
        "",
        "b,1,ZZ,2025-01-01,2025-12-31",
        "FIRST,200,US,2025-01-01,2025-12-31",
    )
    with pytest.raises(ImportRejectedError) as caught:
        run_import(database, project.id, write_file(tmp_path, content))
    assert [(e.row, e.column) for e in caught.value.errors] == [
        (3, "search_volume"),
        (5, "country"),
        (6, "keyword"),
    ]
    assert "row 2" in caught.value.errors[-1].message


def test_error_collection_is_capped(
    tmp_path: Path, database: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("publishing_research.providers.keyword_metrics.MAX_ROW_ERRORS", 3)
    project = make_project(database)
    content = metrics_csv(*[f"k{n},bad,US,2025-01-01,2025-12-31" for n in range(10)])
    with pytest.raises(ImportRejectedError) as caught:
        run_import(database, project.id, write_file(tmp_path, content))
    assert len(caught.value.errors) == 3


def test_only_blank_rows_is_rejected(tmp_path: Path, database: Database) -> None:
    project = make_project(database)
    with pytest.raises(ImportRejectedError, match="no data rows"):
        run_import(database, project.id, write_file(tmp_path, metrics_csv(",,,,")))


@pytest.mark.parametrize("failure", [RuntimeError("crash"), None])
def test_failure_part_way_through_writing_leaves_nothing(
    tmp_path: Path,
    database: Database,
    monkeypatch: pytest.MonkeyPatch,
    failure: Exception | None,
) -> None:
    """A crash, or a database refusal, after rows were already inserted."""
    project = make_project(database)
    original = KeywordRepository.add_metric
    calls = []

    def fail_on_third(self: KeywordRepository, keyword_id: int, evidence_id: int, kind: Any) -> int:
        calls.append(evidence_id)
        if len(calls) == 3:
            if failure is not None:
                raise failure
            return original(self, keyword_id, 999_999, kind)  # rejected by a trigger
        return original(self, keyword_id, evidence_id, kind)

    monkeypatch.setattr(KeywordRepository, "add_metric", fail_on_third)
    content = metrics_csv(*[f"new {n},{n},US,2025-01-01,2025-12-31" for n in range(1, 6)])
    before = dump(database)
    with pytest.raises(RuntimeError if failure else DatabaseError):
        run_import(database, project.id, write_file(tmp_path, content))
    assert len(calls) == 3
    assert dump(database) == before


def test_failure_at_the_final_step_leaves_nothing(
    tmp_path: Path, database: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = make_project(database)

    def explode(*_: object) -> None:
        raise RuntimeError("crash while saving the batch")

    monkeypatch.setattr(imports_module.ImportRepository, "add", explode)
    before = dump(database)
    with pytest.raises(RuntimeError):
        run_import(database, project.id, write_file(tmp_path, metrics_csv()))
    assert dump(database) == before


def test_the_same_bytes_cannot_be_imported_twice(tmp_path: Path, database: Database) -> None:
    project = make_project(database)
    run_import(database, project.id, write_file(tmp_path, metrics_csv(), "a.csv"))
    before = dump(database)
    for name in ("a.csv", "renamed.csv"):
        with pytest.raises(DuplicateError, match="batch 1"):
            run_import(database, project.id, write_file(tmp_path, metrics_csv(), name))
    with pytest.raises(DuplicateError):  # also across importer types
        ImportService(database).import_google_trends(
            project.id, tmp_path / "a.csv", details=details()
        )
    assert dump(database) == before


def test_changed_content_and_other_projects_are_not_duplicates(
    tmp_path: Path, database: Database
) -> None:
    first = make_project(database)
    other = make_project(database, name="Other project")
    path = write_file(tmp_path, metrics_csv())
    run_import(database, first.id, path)
    assert run_import(database, other.id, path).batch.project_id == other.id
    changed = write_file(tmp_path, metrics_csv("first,101,US,2025-01-01,2025-12-31"), "b.csv")
    assert run_import(database, first.id, changed).batch.id == 3


def test_database_blocks_a_duplicate_even_without_the_service_check(
    tmp_path: Path, database: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = make_project(database)
    path = write_file(tmp_path, metrics_csv())
    run_import(database, project.id, path)
    monkeypatch.setattr(imports_module.ImportRepository, "find_active_duplicate", lambda *_: None)
    before = dump(database)
    with pytest.raises(DatabaseError, match="already been imported"):
        run_import(database, project.id, path)
    assert dump(database) == before


def test_retracting_the_source_allows_the_file_again(tmp_path: Path, database: Database) -> None:
    from publishing_research.domain.retraction import RetractionCreate

    project = make_project(database)
    path = write_file(tmp_path, metrics_csv())
    first = run_import(database, project.id, path)
    EvidenceService(database).retract_source(
        first.batch.source_id, RetractionCreate(reason="wrong collection date")
    )
    second = run_import(database, project.id, path)
    assert second.batch.source_id != first.batch.source_id
    assert second.seed_keywords_recorded == 0
    assert second.batch.keywords_created == 0
    assert len(ImportService(database).list_imports(project.id)) == 2
    with pytest.raises(DuplicateError, match="batch 2"):
        run_import(database, project.id, path)


@pytest.mark.parametrize(
    "source_type",
    [
        SourceType.USER_OBSERVATION,
        SourceType.SURVEY,
        SourceType.CUSTOMER_FEEDBACK,
        SourceType.GOOGLE_TRENDS_EXPORT,
    ],
)
def test_some_source_types_cannot_report_search_volume(
    tmp_path: Path, database: Database, source_type: SourceType
) -> None:
    project = make_project(database)
    with pytest.raises(InputError, match="Search volume can only come from"):
        run_import(database, project.id, write_file(tmp_path, metrics_csv()), source_type)


@pytest.mark.parametrize(
    "source",
    [
        {"url": "https://trends.google.com/trends/explore?q=x"},
        {"reference": "downloaded from TRENDS.GOOGLE.CO.UK"},
    ],
)
def test_google_trends_figures_cannot_be_imported_as_volume(
    tmp_path: Path, database: Database, source: dict[str, str]
) -> None:
    project = make_project(database)
    before = dump(database)
    with pytest.raises(InputError, match="relative interest"):
        run_import(database, project.id, write_file(tmp_path, metrics_csv()), **source)
    assert dump(database) == before


@pytest.mark.parametrize(
    "source",
    [
        {"title": " "},
        {"country": "XX"},
        {"collected_on": "0"},
        {"collected_on": "2999-01-01"},
        {"url": "not a url"},
        {"llm_use_permission": "allowed"},
        {"llm_use_permission": "maybe"},
        {"reference": "x" * 1000},
    ],
)
def test_invalid_source_details_are_rejected(
    tmp_path: Path, database: Database, source: dict[str, str]
) -> None:
    from pydantic import ValidationError

    project = make_project(database)
    before = dump(database)
    with pytest.raises(ValidationError):
        run_import(database, project.id, write_file(tmp_path, metrics_csv()), **source)
    assert dump(database) == before


def test_marketplace_exports_stay_blocked_from_llms(tmp_path: Path, database: Database) -> None:
    from pydantic import ValidationError

    project = make_project(database)
    path = write_file(tmp_path, metrics_csv())
    allowed = {"llm_use_permission": "allowed", "llm_permission_basis": "licence"}
    with pytest.raises(ValidationError, match="marketplace"):
        run_import(database, project.id, path, url="https://www.amazon.com/report", **allowed)
    run_import(database, project.id, path, is_marketplace_content=True)
    [source] = EvidenceService(database).list_sources(project.id)
    assert source.is_marketplace_content
    assert not can_send_to_llm(source)


def test_archived_and_missing_projects(tmp_path: Path, database: Database) -> None:
    project = make_project(database)
    ProjectService(database).archive(project.id)
    path = write_file(tmp_path, metrics_csv())
    with pytest.raises(InputError, match="archived"):
        run_import(database, project.id, path)
    with pytest.raises(NotFoundError):
        run_import(database, 99, path)


def test_sample_files_cannot_enter_a_real_project(database: Database) -> None:
    project = make_project(database)
    before = dump(database)
    with pytest.raises(InputError, match="sample project"):
        run_import(database, project.id, SAMPLE_METRICS)
    assert dump(database) == before


def test_anything_imported_into_a_sample_project_is_synthetic(
    tmp_path: Path, database: Database
) -> None:
    load_samples(database, SAMPLE_FILE)
    run_import(database, 1, SAMPLE_METRICS)
    ImportService(database).import_keyword_metrics(  # unmarked file: needs confirmation
        1,
        write_file(tmp_path, metrics_csv()),
        source_type=SourceType.DATA_PROVIDER,
        details=details(),
        confirm_sample_history=True,
    )
    for record in ImportService(database).list_imports(1):
        assert record.source_record.source.is_synthetic
        assert record.source_record.source.collection_method is CollectionMethod.SAMPLE_DATA


def test_large_import(tmp_path: Path, database: Database) -> None:
    project = make_project(database)
    rows = [f"phrase {n},{n},US,2025-01-01,2025-12-31" for n in range(1, 2001)]
    summary = run_import(database, project.id, write_file(tmp_path, metrics_csv(*rows)))
    assert summary.batch.evidence_created == 2000
    assert len(KeywordService(database).list_keywords(project.id)) == 2002
