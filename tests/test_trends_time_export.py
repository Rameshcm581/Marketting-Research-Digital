"""The "Time" layout, tested with a SYNTHETIC fixture.

The fixture reproduces the structure of a Google Trends export that was validated
by hand (see TRENDS_VALIDATION.md). It is NOT that export: its terms are made up,
its values come from a formula below and its dates are different. These tests show
how the importer treats files of this structure. They do not show what Google
produces. Tests of invalid input change a copy of the fixture in one place.
"""

import csv
import hashlib
import io
import itertools
from collections.abc import Callable
from datetime import date, timedelta
from pathlib import Path
from typing import Any

import pytest

from publishing_research.db.database import Database
from publishing_research.db.repositories.keywords import KeywordRepository
from publishing_research.domain.enums import MetricKind, SourceType
from publishing_research.domain.evidence import EvidenceCreate
from publishing_research.domain.imports import ImportSummary
from publishing_research.domain.keyword import KeywordRecord, SupportStatus
from publishing_research.domain.retraction import RetractionCreate
from publishing_research.errors import (
    DatabaseError,
    DuplicateError,
    ImportRejectedError,
    InputError,
)
from publishing_research.providers.csv_table import read_csv_file
from publishing_research.providers.google_trends import parse_google_trends
from publishing_research.services.evidence import EvidenceService
from publishing_research.services.imports import ImportService, check_trends_export
from publishing_research.services.keywords import KeywordService
from tests.factories import evidence_data
from tests.helpers import details, dump, make_project, write_file
from tests.test_cli_and_config import run
from tests.test_database_guards import raw_evidence, raw_insert

NAME = "synthetic_weekly_time_series.csv"
FIXTURE = Path(__file__).parent / "fixtures" / "google_trends" / NAME
TEXT = FIXTURE.read_bytes().decode("ascii")
SHA256 = hashlib.sha256(FIXTURE.read_bytes()).hexdigest()
LINES = TEXT.split("\n")  # LINES[0] is spreadsheet row 1

ONE, TWO = "Example keyword one", "Example keyword two"
TERMS = (ONE, TWO)
FIRST_WEEK = date(2024, 1, 7)
WEEKS = 53
LAST_WEEK = FIRST_WEEK + timedelta(weeks=WEEKS - 1)
# A date inside the last week, so that week is unfinished. It is in the past, so
# these tests do not depend on today's date.
COLLECTED = "2025-01-08"
# A file name of the shape seen on a Worldwide export, with made-up timestamps.
WORLDWIDE_NAME = "time_series_Worldwide_20000101-0000_20000102-0000.csv"


def generated_values() -> list[int]:
    """Term one. Invented by formula, with one highest point and one zero."""
    values = [20 + (week * 13) % 71 for week in range(WEEKS)]
    values[9], values[29] = 100, 0
    return values


def generated_file() -> str:
    """Quoted headings and dates, unquoted numbers, LF, no final newline."""
    rows = [
        f'"{FIRST_WEEK + timedelta(weeks=week)}",{value},0'
        for week, value in enumerate(generated_values())
    ]
    return "\n".join([f'"Time","{ONE}","{TWO}"', *rows])


def source_details(**overrides: Any) -> Any:
    values = {"title": "Synthetic weekly export", "collected_on": COLLECTED, "country": "WW"}
    return details(**{**values, **overrides})


def run_import(
    database: Database, project_id: int, path: Path = FIXTURE, **source: Any
) -> ImportSummary:
    return ImportService(database).import_google_trends(
        project_id, path, details=source_details(**source)
    )


def parse(path: Path = FIXTURE, collected_on: date = date(2025, 1, 8)) -> Any:
    return parse_google_trends(read_csv_file(path), country="WW", collected_on=collected_on)


def independent_reading() -> list[tuple[str, date, int]]:
    """The fixture read with the standard csv module only, not with our parser."""
    header, *rows = list(csv.reader(io.StringIO(TEXT, newline="")))
    return [
        (term, date.fromisoformat(row[0]), int(row[column]))
        for row in rows
        for column, term in enumerate(header[1:], start=1)
    ]


@pytest.fixture
def world(database: Database) -> Database:
    make_project(database, target_country="WW", research_keywords=["example keyword one"])
    return database


def keyword(database: Database, text: str, project_id: int = 1) -> KeywordRecord:
    records = KeywordService(database).list_keywords(project_id)
    return next(r for r in records if r.keyword.text.casefold() == text.casefold())


# ---------------------------------------------------------------- the fixture


def test_the_fixture_is_generated_synthetic_data() -> None:
    content = FIXTURE.read_bytes()
    assert content == generated_file().encode("ascii")
    assert len(LINES) == WEEKS + 1
    assert not content.endswith(b"\n")
    assert b"\r" not in content


def test_all_53_observations_of_both_terms_are_read() -> None:
    parsed = parse()
    assert parsed.data_rows == 53
    assert len(parsed.measurements) == 106
    assert (parsed.values_skipped, parsed.unstored) == (0, ())
    assert list(dict.fromkeys(m.keyword for m in parsed.measurements)) == list(TERMS)
    for term in TERMS:
        assert sum(m.keyword == term for m in parsed.measurements) == 53
    found = [(m.keyword, m.period_start, m.value) for m in parsed.measurements]
    assert found == independent_reading()


def test_dates_are_53_consecutive_weeks() -> None:
    starts = sorted({m.period_start for m in parse().measurements})
    assert (starts[0], starts[-1], len(starts)) == (date(2024, 1, 7), date(2025, 1, 5), 53)
    assert {later - earlier for earlier, later in itertools.pairwise(starts)} == {timedelta(days=7)}
    assert {day.strftime("%A") for day in starts} == {"Sunday"}
    for row in parse().measurements:
        assert row.period_end == row.period_start + timedelta(days=6)


def test_known_values() -> None:
    values = {
        term: [int(m.value) for m in parse().measurements if m.keyword == term] for term in TERMS
    }
    first = values[ONE]
    assert first == generated_values()
    assert (first[0], first[1], first[9], first[29], first[-1]) == (20, 33, 100, 0, 57)
    assert (max(first), first.count(0)) == (100, 1)
    assert values[TWO] == [0] * 53


def test_import_stores_relative_interest_only(world: Database) -> None:
    summary = run_import(world, 1)
    batch = summary.batch
    assert (batch.data_rows, batch.evidence_created, batch.values_skipped) == (53, 106, 0)
    assert (summary.keywords_in_file, batch.keywords_created) == (2, 1)  # one was the user's
    assert summary.countries == ("WW",)
    assert summary.provenance.metric_type is MetricKind.RELATIVE_INTEREST
    assert summary.provenance.source_type is SourceType.GOOGLE_TRENDS_EXPORT

    records = EvidenceService(world).list_evidence(1)
    assert len(records) == 106
    kinds = {(e.metric_name, e.metric_unit, e.country, e.classification.value) for e in records}
    assert kinds == {("relative_interest", "index_0_100", "WW", "reported")}
    links = {m.metric_kind for r in KeywordService(world).list_keywords(1) for m in r.metrics}
    assert links == {MetricKind.RELATIVE_INTEREST}
    assert all("not search volume" in (e.method_note or "") for e in records)
    everything = str(dump(world))
    assert "searches_per_month" not in everything


def test_original_source_and_geography_are_preserved(world: Database) -> None:
    run_import(world, 1, reference="Web search, all categories (noted by me)")
    [source] = EvidenceService(world).list_sources(1)
    assert source.source_type is SourceType.GOOGLE_TRENDS_EXPORT
    assert (source.country, str(source.collected_on)) == ("WW", COLLECTED)
    assert source.reference == (
        f"Web search, all categories (noted by me)\nImported file '{NAME}' (SHA-256 {SHA256})"
    )
    [stored_run] = KeywordService(world).list_runs(1)
    assert stored_run.parameters["checksum"] == SHA256
    assert stored_run.parameters["file_name"] == NAME
    first = EvidenceService(world).list_evidence(1)[0]
    assert f"row 2: '{ONE}' = 20 relative interest" in first.excerpt
    assert "WW, as given at import; the file names none" in first.excerpt


def test_summary_notes_state_what_the_file_does_not(world: Database) -> None:
    notes = " | ".join(run_import(world, 1).notes)
    assert "NOT search volume" in notes
    assert "names no geography: WW is recorded because you gave --country WW" in notes
    assert "whether a heading is a search term or a topic" in notes
    assert "period(s) starting 2025-01-05 had not ended before" in notes


def test_only_the_unfinished_week_is_marked(world: Database) -> None:
    run_import(world, 1)
    marked = {
        str(e.period_start)
        for e in EvidenceService(world).list_evidence(1)
        if "may be incomplete" in (e.method_note or "")
    }
    assert marked == {str(LAST_WEEK)}


@pytest.mark.parametrize(
    ("collected", "unfinished"),
    [
        (date(2025, 1, 12), 0),  # the day after the last week ended
        (date(2025, 1, 11), 1),  # its last day is still running
        (date(2025, 1, 8), 1),
    ],
)
def test_a_week_is_finished_only_after_its_last_day(collected: date, unfinished: int) -> None:
    parsed = parse(collected_on=collected)
    assert sum("had not ended" in note for note in parsed.notes) == unfinished
    assert sum("may be incomplete" in m.method_note for m in parsed.measurements) == 2 * unfinished


# ---------------------------------------------------------------- zero values


def test_zeros_stay_zero_and_are_not_dropped(world: Database) -> None:
    run_import(world, 1)
    all_zero = keyword(world, TWO)
    stored = [m.evidence_record.evidence for m in all_zero.metrics]
    assert [e.metric_value for e in stored] == [0] * 53
    assert all_zero.status is SupportStatus.UNVERIFIED
    mixed = keyword(world, ONE)
    values = [m.evidence_record.evidence.metric_value for m in mixed.metrics]
    assert values == generated_values()  # its zero is kept in place among the numbers
    assert mixed.status is SupportStatus.SUPPORTED


def test_a_zero_is_not_proof_of_zero_searches(world: Database) -> None:
    summary = run_import(world, 1)
    all_zero = keyword(world, TWO)
    for metric in all_zero.metrics:
        evidence = metric.evidence_record.evidence
        # The zero is a position on a relative scale, never a count of searches.
        assert (evidence.metric_name, evidence.metric_unit) == (
            "relative_interest",
            "index_0_100",
        )
        assert metric.metric_kind is MetricKind.RELATIVE_INTEREST
        assert "does not show that there were no searches" in (evidence.method_note or "")
        assert "searches per month" not in evidence.excerpt
    nonzero = keyword(world, ONE).metrics[0].evidence_record.evidence
    assert "no searches" not in (nonzero.method_note or "")
    notes = " | ".join(summary.notes)
    assert "does NOT show that there were no searches" in notes
    assert f"Every stored value for '{TWO}' is 0" in notes
    assert f"Every stored value for '{ONE}'" not in notes


def test_a_zero_cannot_be_restated_as_zero_search_volume(world: Database) -> None:
    source_id = run_import(world, 1).batch.source_id
    data = EvidenceCreate.model_validate(
        evidence_data(
            source_id,
            metric_name="search_volume",
            metric_unit="searches_per_month",
            metric_value=0,
        )
    )
    with pytest.raises(InputError, match="not search volume"):
        EvidenceService(world).add_evidence(data)
    with pytest.raises(DatabaseError, match="relative_interest"):
        raw_insert(
            world,
            "evidence",
            raw_evidence(
                source_id=source_id,
                metric_name="search_volume",
                metric_value=0,
                metric_unit="searches_per_month",
            ),
        )


def test_the_file_cannot_be_imported_as_search_volume(world: Database) -> None:
    before = dump(world)
    with pytest.raises(ImportRejectedError, match="missing column 'search_volume'"):
        ImportService(world).import_keyword_metrics(
            1, FIXTURE, source_type=SourceType.DATA_PROVIDER, details=source_details()
        )
    assert dump(world) == before


def test_command_line_explains_an_all_zero_keyword(
    capsys: pytest.CaptureFixture[str],
) -> None:
    from tests.test_cli_and_config import CREATE

    run(capsys, "init-db")
    run(capsys, *CREATE)
    code, out, err = run(
        capsys, "import", "trends", "1", "--file", str(FIXTURE), "--title", "t",
        "--collected-on", COLLECTED, "--country", "WW",
    )  # fmt: skip
    assert code == 0, err
    assert "Evidence records saved:  106" in out
    assert "Metric type:             relative_interest" in out
    _, listed, _ = run(capsys, "keywords", "list", "1")
    assert listed.count("all 53 stored point(s) are 0. This does NOT show that there") == 1
    assert "highest 100; 53 numeric point(s), 52 above zero" in listed
    assert "searches_per_month" not in listed
    _, supported, _ = run(capsys, "keywords", "list", "1", "--supported-only")
    assert TWO not in supported


def test_retraction_removes_support_and_the_zero_statement(
    world: Database, capsys: pytest.CaptureFixture[str]
) -> None:
    source_id = run_import(world, 1).batch.source_id
    EvidenceService(world).retract_source(source_id, RetractionCreate(reason="test"))
    assert keyword(world, ONE).status is SupportStatus.UNVERIFIED
    _, listed, _ = run(capsys, "--db", str(world.path), "keywords", "list", "1")
    assert "relative_interest" not in listed


# ---------------------------------------------------------------- geography and metadata


def test_a_worldwide_file_name_cannot_be_imported_as_a_country(
    tmp_path: Path, world: Database
) -> None:
    path = write_file(tmp_path, FIXTURE.read_bytes(), WORLDWIDE_NAME)
    before = dump(world)
    with pytest.raises(ImportRejectedError, match="file name says this export is Worldwide"):
        run_import(world, 1, path, country="US")
    assert dump(world) == before


@pytest.mark.parametrize(
    ("name", "country"),
    [
        ("export.csv", "US"),  # nothing to contradict
        ("export.csv", "WW"),
        ("time_series_US_20000101-0000_20000102-0000.csv", "WW"),  # never read as US
        ("Worldwide.csv", "US"),  # not the observed pattern
        (WORLDWIDE_NAME, "WW"),  # agrees with --country
    ],
)
def test_geography_comes_only_from_the_user(
    tmp_path: Path, world: Database, name: str, country: str
) -> None:
    path = write_file(tmp_path, FIXTURE.read_bytes(), name)
    summary = run_import(world, 1, path, country=country)
    assert summary.countries == (country,)
    assert EvidenceService(world).list_sources(1)[0].country == country


@pytest.mark.parametrize("option", ["--country", "--collected-on", "--title"])
def test_source_metadata_is_required(capsys: pytest.CaptureFixture[str], option: str) -> None:
    arguments = ["--title", "t", "--collected-on", COLLECTED, "--country", "WW"]
    position = arguments.index(option)
    del arguments[position : position + 2]
    with pytest.raises(SystemExit) as stopped:
        run(capsys, "import", "trends", "1", "--file", str(FIXTURE), *arguments)
    assert stopped.value.code == 2
    assert option in capsys.readouterr().err


def test_collection_date_before_the_last_week_is_rejected(world: Database) -> None:
    before = dump(world)
    with pytest.raises(ImportRejectedError) as caught:
        run_import(world, 1, collected_on="2025-01-04")
    [error] = caught.value.errors
    assert (error.row, error.column) == (54, "Time")
    assert "after the collection date" in error.message
    assert dump(world) == before


# ---------------------------------------------------------------- invalid input


def with_line(row: int, text: str) -> str:
    lines = list(LINES)
    lines[row - 1] = text
    return "\n".join(lines)


def with_date(row: int, value: str) -> str:
    _, first, second = LINES[row - 1].split(",")
    return with_line(row, f'"{value}",{first},{second}')


@pytest.mark.parametrize(
    ("value", "message"),
    [
        ("2024-13-01", "not a real calendar date"),
        ("2024-02-30", "not a real calendar date"),
        ("03/03/2024", "YYYY-MM-DD"),
        ("03-03-2024", "YYYY-MM-DD"),
        ("2024-03-03T00", "YYYY-MM-DD"),
        ("2024-03", "YYYY-MM-DD"),
        ("1709424000", "YYYY-MM-DD"),
        ("", "YYYY-MM-DD"),
        ("2024-03-04", "must be 7 days after"),  # a day late
        ("2024-03-10", "must be 7 days after"),  # skips a week
        ("2024-02-25", "repeats the previous date"),
        ("2024-02-18", "dates must increase"),
        ("2025-03-02", "after the collection date"),
    ],
)
def test_invalid_dates_are_reported_once_and_save_nothing(
    tmp_path: Path, world: Database, value: str, message: str
) -> None:
    assert LINES[9].startswith('"2024-03-03"')  # spreadsheet row 10
    before = dump(world)
    with pytest.raises(ImportRejectedError) as caught:
        run_import(world, 1, write_file(tmp_path, with_date(10, value)))
    [error] = caught.value.errors  # the rows after it are not blamed
    assert (error.row, error.column) == (10, "Time")
    assert message in error.message
    assert dump(world) == before


def test_two_bad_dates_are_both_reported(tmp_path: Path, world: Database) -> None:
    content = with_date(10, "x").split("\n")
    content[10] = content[10].replace("2024-03-10", "y")
    with pytest.raises(ImportRejectedError) as caught:
        run_import(world, 1, write_file(tmp_path, "\n".join(content)))
    assert [e.row for e in caught.value.errors] == [10, 11]


@pytest.mark.parametrize(
    "rows",
    [
        "2024-01-01,1\n2024-01-02,2",  # daily
        "2024-09-01,1\n2024-09-29,2",  # 28 days apart, as months can be
        "2024-01-07,1\n2024-01-21,2",  # every second week
    ],
)
def test_only_weekly_time_exports_are_accepted(tmp_path: Path, world: Database, rows: str) -> None:
    before = dump(world)
    with pytest.raises(ImportRejectedError, match="only weekly 'Time' exports"):
        run_import(world, 1, write_file(tmp_path, f"Time,a\n{rows}\n"))
    assert dump(world) == before


def test_one_row_cannot_show_that_data_is_weekly(tmp_path: Path, world: Database) -> None:
    before = dump(world)
    with pytest.raises(ImportRejectedError, match="at least two rows"):
        run_import(world, 1, write_file(tmp_path, "\n".join(LINES[:2])))
    assert dump(world) == before


def without_column(index: int) -> str:
    return "\n".join(
        ",".join(cell for i, cell in enumerate(line.split(",")) if i != index) for line in LINES
    )


@pytest.mark.parametrize(
    ("content", "message"),
    [
        (without_column(0), "not a recognised Google Trends"),  # no date column
        ("\n".join(line.split(",")[0] for line in LINES), "no search term column"),
        ("\n".join(LINES[1:]), "not a recognised Google Trends"),  # no header
        (with_line(1, f'"Time","{ONE}"'), "expected 2 fields but found 3"),
        (with_line(1, f'"Time","{ONE}",""'), "heading is empty"),
        (with_line(10, '"2024-03-03",53'), "expected 3 fields but found 2"),
    ],
    ids=["no Time", "no terms", "no header", "heading missing", "empty heading", "short row"],
)
def test_missing_columns_are_rejected(
    tmp_path: Path, world: Database, content: str, message: str
) -> None:
    before = dump(world)
    with pytest.raises(ImportRejectedError, match=message):
        run_import(world, 1, write_file(tmp_path, content))
    assert dump(world) == before


@pytest.mark.parametrize("value", ["", "101", "-1", "4.5", "080", "n/a", "false", "< 1"])
def test_invalid_values_name_the_row_and_column(
    tmp_path: Path, world: Database, value: str
) -> None:
    before = dump(world)
    with pytest.raises(ImportRejectedError) as caught:
        run_import(world, 1, write_file(tmp_path, with_line(10, f'"2024-03-03",53,{value}')))
    [error] = caught.value.errors
    assert (error.row, error.column) == (10, TWO)
    assert "0 to 100" in error.message
    assert dump(world) == before


@pytest.mark.parametrize(
    ("heading", "message"),
    [
        ('"Example term","example  TERM"', "more than one column"),
        ('"Example term: (United States)","Other"', "also names a geography"),
        ('"Example term (Worldwide)","Other"', "also names a geography"),
        ('"Example term","Other (Canada)"', "also names a geography"),
        (f'"Example term","{"x" * 101}"', "printable characters"),
    ],
)
def test_ambiguous_headings_are_rejected(
    tmp_path: Path, world: Database, heading: str, message: str
) -> None:
    before = dump(world)
    with pytest.raises(ImportRejectedError, match=message) as caught:
        run_import(world, 1, write_file(tmp_path, with_line(1, f'"Time",{heading}')))
    assert caught.value.errors[0].row == 1
    assert caught.value.errors[0].column
    assert dump(world) == before


def test_terms_may_contain_other_parentheses(tmp_path: Path, world: Database) -> None:
    content = with_line(1, '"Time","python (programming)","Other"')
    summary = run_import(world, 1, write_file(tmp_path, content))
    assert summary.keywords_in_file == 2


@pytest.mark.parametrize(
    "content",
    [
        "Category: All categories\n\n" + TEXT,
        TEXT.replace('"Time"', '"time"'),
        TEXT.replace('"Time"', '"Date"'),
        TEXT.replace(",", ";"),
    ],
    ids=["Category line", "lower case", "other word", "semicolons"],
)
def test_unobserved_variations_of_the_header_are_rejected(
    tmp_path: Path, world: Database, content: str
) -> None:
    before = dump(world)
    with pytest.raises(ImportRejectedError, match="not a recognised Google Trends"):
        run_import(world, 1, write_file(tmp_path, content))
    assert dump(world) == before


def test_a_failure_while_writing_saves_nothing(
    world: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    original = KeywordRepository.add_metric
    calls: list[int] = []

    def fail_late(self: KeywordRepository, keyword_id: int, evidence_id: int, kind: Any) -> int:
        calls.append(evidence_id)
        if len(calls) == 100:
            raise RuntimeError("crash")
        return original(self, keyword_id, evidence_id, kind)

    monkeypatch.setattr(KeywordRepository, "add_metric", fail_late)
    before = dump(world)
    with pytest.raises(RuntimeError):
        run_import(world, 1)
    assert len(calls) == 100
    assert dump(world) == before


# ---------------------------------------------------------------- duplicates and isolation


def swap_terms(text: str) -> str:
    return "\n".join(
        ",".join([cells[0], cells[2], cells[1]])
        for cells in (line.split(",") for line in text.split("\n"))
    )


RESAVED: dict[str, Callable[[str], str]] = {
    "CRLF": lambda text: text.replace("\n", "\r\n"),
    "final newline added": lambda text: text + "\n",
    "quotes removed": lambda text: text.replace('"', ""),
    "term columns swapped": swap_terms,
}


def test_the_same_file_cannot_be_imported_twice(world: Database) -> None:
    run_import(world, 1)
    before = dump(world)
    with pytest.raises(DuplicateError, match="This file was already imported"):
        run_import(world, 1)
    assert dump(world) == before


@pytest.mark.parametrize("change", list(RESAVED))
def test_a_resaved_copy_is_a_duplicate(tmp_path: Path, world: Database, change: str) -> None:
    run_import(world, 1)
    path = write_file(tmp_path, RESAVED[change](TEXT))
    before = dump(world)
    with pytest.raises(DuplicateError, match="same data"):
        run_import(world, 1, path)
    assert dump(world) == before


def test_a_changed_value_is_not_a_duplicate(tmp_path: Path, world: Database) -> None:
    run_import(world, 1)
    path = write_file(tmp_path, with_line(10, '"2024-03-03",54,0'))
    assert run_import(world, 1, path).provenance.same_content_as == ()


def test_another_project_can_import_it_and_stays_separate(world: Database) -> None:
    other = make_project(world, name="Other", target_country="WW").id
    first = run_import(world, 1)
    run_import(world, other)
    evidence = EvidenceService(world)
    assert {e.id for e in evidence.list_evidence(1)}.isdisjoint(
        e.id for e in evidence.list_evidence(other)
    )
    evidence.retract_source(first.batch.source_id, RetractionCreate(reason="test"))
    assert keyword(world, ONE).status is SupportStatus.UNVERIFIED
    assert keyword(world, ONE, other).status is SupportStatus.SUPPORTED


# ---------------------------------------------------------------- existing layouts and dry run


@pytest.mark.parametrize(
    ("header", "rows"),
    [
        ("Week", "2024-01-07,42\n2024-01-21,<1"),  # whole weeks, gaps still allowed
        ("Day", "2024-01-07,42\n2024-01-09,<1"),
        ("Month", "2024-01,42\n2024-03,<1"),
    ],
)
def test_earlier_layouts_still_work(tmp_path: Path, header: str, rows: str) -> None:
    content = f"Category: All categories\n\n{header},a: (Worldwide)\n{rows}\n"
    parsed = parse(write_file(tmp_path, content))
    assert [(m.keyword, int(m.value)) for m in parsed.measurements] == [("a", 42)]
    assert parsed.values_skipped == 1
    assert not any("names no geography" in note for note in parsed.notes)


def test_dry_run_accepts_the_fixture_without_showing_its_terms(
    capsys: pytest.CaptureFixture[str],
) -> None:
    result = check_trends_export(FIXTURE, country="WW", collected_on=COLLECTED)
    export = result.accepted
    assert export is not None
    assert (export.period_column, export.data_rows, export.gaps) == ("Time", 53, 0)
    assert (export.geography_in_file, export.unfinished_periods) == (False, 1)
    assert [(t.numeric, t.zeros, t.below_one) for t in export.terms] == [(53, 1, 0), (53, 53, 0)]
    code, out, _ = run(
        capsys, "import", "trends-check", "--file", str(FIXTURE), "--country", "WW",
        "--collected-on", COLLECTED,
    )  # fmt: skip
    assert code == 0
    assert "NOT named in the file" in out
    assert "Unfinished periods: 1" in out
    assert "example keyword" not in out.casefold()


def test_dry_run_reports_the_geography_of_earlier_layouts_as_checked(tmp_path: Path) -> None:
    content = "Week,a: (Worldwide)\n2024-01-07,1\n"
    result = check_trends_export(
        write_file(tmp_path, content), country="WW", collected_on=COLLECTED
    )
    assert result.accepted is not None
    assert (result.accepted.geography_in_file, result.accepted.unfinished_periods) == (True, 0)
