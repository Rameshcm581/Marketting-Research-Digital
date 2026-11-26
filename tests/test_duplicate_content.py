"""Duplicate detection: exact bytes (migration 0002) and parsed data (migration 0003)."""

from datetime import date
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from publishing_research.db.database import Database
from publishing_research.db.repositories.imports import ImportRepository
from publishing_research.db.repositories.runs import RunRepository
from publishing_research.domain.enums import MetricKind, SourceType
from publishing_research.domain.imports import ImportSummary
from publishing_research.domain.provenance import (
    DataPoint,
    content_fingerprint,
    figures_fingerprint,
)
from publishing_research.domain.retraction import RetractionCreate
from publishing_research.errors import DatabaseError, DuplicateError, InputError
from publishing_research.services.evidence import EvidenceService
from publishing_research.services.imports import ImportService
from tests.helpers import METRICS_HEADER, details, dump, make_project, metrics_csv, write_file

REASON = RetractionCreate(reason="test")
FULL = f"{METRICS_HEADER},classification,method_note"
BASE = metrics_csv(
    "Ocean Animals,1200,US,2025-01-01,2025-12-31,estimate,Provider model v2",
    "sea turtle,0,US,2025-01-01,2025-12-31,reported,",
    header=FULL,
)
TRENDS = """Category: All categories

Week,alpha: (United States),beta: (United States)
2025-01-05,40,<1
2025-01-12,100,0
2025-01-19,<1,<1
"""


def volumes(database: Database, path: Path, project: int = 1, **extra: Any) -> ImportSummary:
    return ImportService(database).import_keyword_metrics(
        project,
        path,
        source_type=SourceType.DATA_PROVIDER,
        details=details(),
        **extra,
    )


def trends(database: Database, path: Path, project: int = 1, **extra: Any) -> ImportSummary:
    return ImportService(database).import_google_trends(project, path, details=details(), **extra)


@pytest.fixture
def loaded(tmp_path: Path, database: Database) -> Database:
    """Project 1 with BASE and TRENDS imported."""
    make_project(database)
    volumes(database, write_file(tmp_path, BASE, "base.csv"))
    trends(database, write_file(tmp_path, TRENDS, "trends.csv"))
    return database


# ---------------------------------------------------------------- the required cases


def test_1_same_file_twice(tmp_path: Path, loaded: Database) -> None:
    before = dump(loaded)
    with pytest.raises(DuplicateError, match="This file was already imported"):
        volumes(loaded, tmp_path / "base.csv")
    with pytest.raises(DuplicateError, match="This file was already imported"):
        trends(loaded, tmp_path / "trends.csv")
    assert dump(loaded) == before


@pytest.mark.parametrize("newline", ["\r\n", "\r"], ids=["CRLF", "CR"])
@pytest.mark.parametrize("kind", ["volumes", "trends"])
def test_2_different_line_endings(
    tmp_path: Path, loaded: Database, kind: str, newline: str
) -> None:
    importer, original = (volumes, BASE) if kind == "volumes" else (trends, TRENDS)
    path = write_file(tmp_path, original.replace("\n", newline), "again.csv")
    before = dump(loaded)
    with pytest.raises(DuplicateError, match=r"same data .* only the file differs"):
        importer(loaded, path)
    assert dump(loaded) == before


HARMLESS = {
    "byte-order mark": b"\xef\xbb\xbf" + BASE.encode(),
    "padded cells": BASE.replace(",", " , "),
    "blank lines": BASE.replace("\n", "\n\n"),
    "no final newline": BASE.rstrip("\n"),
    "every cell quoted": "\n".join(
        ",".join(f'"{cell}"' for cell in line.split(",")) for line in BASE.splitlines()
    ),
    "keyword case and spacing": BASE.replace("Ocean Animals", "  ocean    ANIMALS "),
    "leading zeros": BASE.replace(",1200,", ",001200,"),
    "country in lower case": BASE.replace(",US,", ",us,"),
    "label in capitals": BASE.replace(",estimate,", ",ESTIMATE,"),
    "default label left out": BASE.replace(",reported,", ",,"),
    "spacing in the method note": BASE.replace("Provider model v2", "Provider   model  v2"),
}


@pytest.mark.parametrize("variant", list(HARMLESS))
def test_3_harmless_formatting(tmp_path: Path, loaded: Database, variant: str) -> None:
    path = write_file(tmp_path, HARMLESS[variant], "again.csv")
    before = dump(loaded)
    with pytest.raises(DuplicateError, match="same data"):
        volumes(loaded, path)
    assert dump(loaded) == before


def reorder_columns(text: str, order: list[int]) -> str:
    return "".join(",".join(line.split(",")[i] for i in order) + "\n" for line in text.splitlines())


def test_4_different_column_and_row_order(tmp_path: Path, loaded: Database) -> None:
    columns = reorder_columns(BASE, [6, 4, 0, 2, 5, 1, 3])
    header, first, second = BASE.splitlines()
    rows = f"{header}\n{second}\n{first}\n"
    swapped_terms = "Category: All categories\n\n" + reorder_columns(
        TRENDS.split("\n\n")[1], [0, 2, 1]
    )
    for importer, content in ((volumes, columns), (volumes, rows), (trends, swapped_terms)):
        with pytest.raises(DuplicateError, match="same data"):
            importer(loaded, write_file(tmp_path, content, "again.csv"))


@pytest.mark.parametrize(
    ("old", "new"),
    [
        (",1200,", ",1201,"),
        (",0,US", ",1,US"),
        ("Ocean Animals", "Ocean Animal"),
        (",US,2025-01-01,2025-12-31,estimate", ",CA,2025-01-01,2025-12-31,estimate"),
        ("2025-01-01,2025-12-31,estimate", "2025-02-01,2025-12-31,estimate"),
        ("2025-12-31,reported", "2025-11-30,reported"),
        ("sea turtle,0,US,2025-01-01,2025-12-31,reported,\n", ""),
    ],
    ids=["value", "zero", "keyword", "country", "start", "end", "row removed"],
)
def test_5_a_real_change_is_not_a_duplicate(
    tmp_path: Path, loaded: Database, old: str, new: str
) -> None:
    assert old in BASE
    path = write_file(tmp_path, BASE.replace(old, new, 1), "changed.csv")
    summary = volumes(loaded, path)
    assert summary.provenance.same_content_as == ()
    assert len(ImportService(loaded).list_imports(1)) == 3


@pytest.mark.parametrize(
    ("old", "new"),
    [
        ("2025-01-05,40,<1", "2025-01-05,41,<1"),
        ("2025-01-05,40,<1", "2025-01-05,40,0"),
        ("2025-01-12,100,0", "2025-01-12,100,<1"),
        ("2025-01-19,<1,<1", "2025-01-26,<1,<1"),  # only unstored cells move
        ("2025-01-19,<1,<1\n", ""),
    ],
    ids=["value", "<1 to zero", "zero to <1", "date of <1 cells", "<1 row removed"],
)
def test_5_a_real_trends_change_is_not_a_duplicate(
    tmp_path: Path, loaded: Database, old: str, new: str
) -> None:
    assert old in TRENDS
    path = write_file(tmp_path, TRENDS.replace(old, new), "changed.csv")
    assert trends(loaded, path).provenance.same_content_as == ()


def test_5_changed_labels_are_accepted_with_a_warning(tmp_path: Path, loaded: Database) -> None:
    path = write_file(tmp_path, BASE.replace("model v2", "model v3"), "changed.csv")
    summary = volumes(loaded, path)
    assert any("Batch 1 holds the same figures" in note for note in summary.notes)
    first = ImportService(loaded).list_imports(1)[0]
    assert first.provenance is not None
    assert summary.provenance.figures_fingerprint == first.provenance.figures_fingerprint
    assert summary.provenance.content_fingerprint != first.provenance.content_fingerprint


def test_6_the_same_data_in_two_projects(tmp_path: Path, loaded: Database) -> None:
    other = make_project(loaded, name="Other").id
    same_bytes = volumes(loaded, tmp_path / "base.csv", other)
    resaved = write_file(tmp_path, TRENDS.replace("\n", "\r\n"), "again.csv")
    new_bytes = trends(loaded, resaved, other)
    for summary in (same_bytes, new_bytes):
        assert summary.batch.project_id == other
        assert summary.provenance.same_content_as == ()
        assert not any("same figures" in note for note in summary.notes)


# ---------------------------------------------------------------- history and override


def test_the_category_line_is_not_part_of_the_data(tmp_path: Path, loaded: Database) -> None:
    """A documented choice: the same numbers under another category need a reason."""
    path = write_file(tmp_path, TRENDS.replace("All categories", "Books"), "books.csv")
    with pytest.raises(DuplicateError, match="same data"):
        trends(loaded, path)
    trends(loaded, path, same_content_reason="Books category, downloaded separately")


def test_a_reason_allows_it_and_is_recorded(tmp_path: Path, loaded: Database) -> None:
    path = write_file(tmp_path, BASE.replace("\n", "\r\n"), "again.csv")
    earlier = dump(loaded)
    summary = volumes(loaded, path, same_content_reason="  Second tool, same figures  ")

    assert summary.provenance.same_content_reason == "Second tool, same figures"
    assert summary.provenance.same_content_as == (1,)
    assert any("Both now count as separate evidence" in note for note in summary.notes)
    records = ImportService(loaded).list_imports(1)
    assert records[-1].provenance == summary.provenance
    assert len(records) == 3  # nothing merged or replaced
    after = dump(loaded)
    for table, rows in earlier.items():
        if table != "sqlite_sequence":
            assert after[table][: len(rows)] == rows, table

    # A third copy names both earlier batches.
    third = write_file(tmp_path, BASE.replace("\n", "\r"), "third.csv")
    with pytest.raises(DuplicateError, match="batch 1"):
        volumes(loaded, third)
    assert volumes(loaded, third, same_content_reason="again").provenance.same_content_as == (1, 3)


@pytest.mark.parametrize("reason", ["", "   ", "\n\t"])
def test_a_blank_reason_does_not_count(tmp_path: Path, loaded: Database, reason: str) -> None:
    path = write_file(tmp_path, BASE.replace("\n", "\r\n"), "again.csv")
    with pytest.raises(DuplicateError):
        volumes(loaded, path, same_content_reason=reason)


@pytest.mark.parametrize("reason", ["x" * 501, "bad\x00reason"])
def test_an_invalid_reason_writes_nothing(tmp_path: Path, loaded: Database, reason: str) -> None:
    path = write_file(tmp_path, BASE.replace("\n", "\r\n"), "again.csv")
    before = dump(loaded)
    with pytest.raises(ValidationError):
        volumes(loaded, path, same_content_reason=reason)
    assert dump(loaded) == before


def test_an_unneeded_reason_is_not_recorded(tmp_path: Path, loaded: Database) -> None:
    path = write_file(tmp_path, metrics_csv(), "new.csv")
    summary = volumes(loaded, path, same_content_reason="just in case")
    assert summary.provenance.same_content_reason is None
    assert any("was not needed" in note for note in summary.notes)


def test_a_reason_cannot_bypass_the_exact_file_check(tmp_path: Path, loaded: Database) -> None:
    with pytest.raises(DuplicateError, match="This file was already imported"):
        volumes(loaded, tmp_path / "base.csv", same_content_reason="please")


def test_a_reason_cannot_bypass_synthetic_protection(tmp_path: Path, database: Database) -> None:
    make_project(database)
    sample = Path(__file__).parent.parent / "data" / "samples" / "sample_keyword_metrics.csv"
    body = sample.read_text(encoding="utf-8").partition("\n")[2]
    with pytest.raises(InputError, match="synthetic sample data"):
        volumes(database, write_file(tmp_path, body), same_content_reason="it is mine")
    assert ImportService(database).list_imports(1) == []


def test_retracting_the_source_lifts_the_check(tmp_path: Path, loaded: Database) -> None:
    path = write_file(tmp_path, BASE.replace("\n", "\r\n"), "again.csv")
    EvidenceService(loaded).retract_source(1, REASON)
    assert volumes(loaded, path).provenance.same_content_as == ()
    assert len(ImportService(loaded).list_imports(1)) == 3  # the retracted batch remains


def test_retracting_one_record_does_not_lift_the_check(tmp_path: Path, loaded: Database) -> None:
    EvidenceService(loaded).retract_evidence(1, REASON)
    path = write_file(tmp_path, BASE.replace("\n", "\r\n"), "again.csv")
    with pytest.raises(DuplicateError, match="retract that source"):
        volumes(loaded, path)


@pytest.mark.parametrize("kind", ["volumes", "trends"])
def test_database_blocks_same_data_without_the_service_check(
    tmp_path: Path, loaded: Database, monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    monkeypatch.setattr(ImportRepository, "active_with_content", lambda *_: [])
    importer, original = (volumes, BASE) if kind == "volumes" else (trends, TRENDS)
    path = write_file(tmp_path, original.replace("\n", "\r\n"), "again.csv")
    before = dump(loaded)
    with pytest.raises(DatabaseError, match="this data has already been imported"):
        importer(loaded, path)
    assert dump(loaded) == before


def test_the_check_is_repeated_under_the_write_lock(
    tmp_path: Path, database: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    make_project(database)
    first = write_file(tmp_path, BASE, "a.csv")
    second = write_file(tmp_path, BASE.replace("\n", "\r\n"), "b.csv")
    original = ImportService._save
    raced = []

    def another_process_first(self: ImportService, *args: Any) -> Any:
        if not raced:
            raced.append(True)
            volumes(database, second)
        return original(self, *args)

    monkeypatch.setattr(ImportService, "_save", another_process_first)
    with pytest.raises(DuplicateError, match="same data"):
        volumes(database, first)
    assert len(ImportService(database).list_imports(1)) == 1


def test_failure_while_recording_provenance_leaves_nothing(
    tmp_path: Path, database: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    make_project(database)
    original = RunRepository.start

    def incomplete(self: RunRepository, *args: Any) -> int:
        project_id, agent, parameters = args
        parameters.pop("figures_fingerprint")
        return original(self, project_id, agent, parameters)

    monkeypatch.setattr(RunRepository, "start", incomplete)
    before = dump(database)
    with pytest.raises(DatabaseError, match="must record its provenance"):
        volumes(database, write_file(tmp_path, BASE))
    assert dump(database) == before  # evidence written before the refusal is rolled back


# ---------------------------------------------------------------- fingerprint rules


def point(**changes: Any) -> DataPoint:
    values: dict[str, Any] = {
        "keyword_key": "k",
        "country": "US",
        "period_start": date(2025, 1, 1),
        "period_end": date(2025, 1, 31),
        "value": 5,
        "classification": "reported",
        "method_note": "",
    }
    return DataPoint(**{**values, **changes})


def test_fingerprints_are_stable_and_ignore_order() -> None:
    points = [point(), point(keyword_key="other")]
    for fingerprint in (content_fingerprint, figures_fingerprint):
        first = fingerprint(MetricKind.SEARCH_VOLUME, points)
        assert first == fingerprint(MetricKind.SEARCH_VOLUME, list(reversed(points)))
        assert first != fingerprint(MetricKind.RELATIVE_INTEREST, points)
    # Pinned: stored fingerprints must keep their meaning in later releases.
    assert (
        content_fingerprint(MetricKind.SEARCH_VOLUME, [point()])
        == "e00c6677d9458d202c563768be14761d59e97f397c2517bda77431953b4af805"
    )
    assert (
        figures_fingerprint(MetricKind.SEARCH_VOLUME, [point()])
        == "fc3f49bb5237fad40a43f7694551587652edbd6c5abcafa1f9ca6431ac939bb8"
    )


def test_labels_count_for_content_but_not_for_figures() -> None:
    kind = MetricKind.SEARCH_VOLUME
    changed = point(classification="estimate", method_note="model")
    assert figures_fingerprint(kind, [point()]) == figures_fingerprint(kind, [changed])
    assert content_fingerprint(kind, [point()]) != content_fingerprint(kind, [changed])


def test_repeated_points_are_not_collapsed() -> None:
    kind = MetricKind.SEARCH_VOLUME
    assert figures_fingerprint(kind, [point()]) != figures_fingerprint(kind, [point(), point()])


def test_no_value_differs_from_zero() -> None:
    kind = MetricKind.RELATIVE_INTEREST
    assert figures_fingerprint(kind, [point(value=None)]) != figures_fingerprint(
        kind, [point(value=0)]
    )


def test_separators_inside_text_cannot_collide() -> None:
    kind = MetricKind.SEARCH_VOLUME
    first = content_fingerprint(kind, [point(classification="a", method_note='b", "c')])
    second = content_fingerprint(kind, [point(classification='a", "b', method_note="c")])
    assert first != second
