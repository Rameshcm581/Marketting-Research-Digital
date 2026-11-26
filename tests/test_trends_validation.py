"""What the Trends parser accepts, and the shareable dry run used to validate real exports.

Every file here is hand-made. These tests describe the parser. They do NOT show
that Google exports look like this: see TRENDS_VALIDATION.md.
"""

import re
from datetime import date
from pathlib import Path

import pytest

from publishing_research.db.database import Database
from publishing_research.errors import ImportRejectedError, InputError
from publishing_research.providers import csv_table
from publishing_research.providers.csv_table import read_csv_file
from publishing_research.providers.google_trends import parse_google_trends
from publishing_research.services.imports import check_trends_export
from tests.helpers import dump, make_project, write_file
from tests.test_cli_and_config import run

COLLECTED = date(2026, 1, 15)
HEADER = "Week,a: (United States)"
ROWS = "2025-01-05,4\n2025-01-12,5"
BASE = f"Category: All categories\n\n{HEADER}\n{ROWS}\n"


def parse(tmp_path: Path, content: str | bytes) -> list[tuple[str, int]]:
    parsed = parse_google_trends(
        read_csv_file(write_file(tmp_path, content)), country="US", collected_on=COLLECTED
    )
    return [(str(m.period_start), int(m.value)) for m in parsed.measurements]


ACCEPTED = {
    "no Category line": f"{HEADER}\n{ROWS}\n",
    "several Category lines": "Category: A\nCategory: B\n" + BASE,
    "quoted Category line with a comma": f'"Category: Books, Lit"\n\n{HEADER}\n{ROWS}\n',
    "Category padded by a spreadsheet": f"Category: All,,\n,,\n{HEADER}\n{ROWS}\n",
    "spaces around header cells": BASE.replace(HEADER, " Week , a: (United States) "),
    "every cell quoted": '"Week","a: (United States)"\n"2025-01-05","4"\n"2025-01-12","5"\n',
    "UTF-8 byte-order mark": b"\xef\xbb\xbf" + BASE.encode(),
    "CRLF": BASE.replace("\n", "\r\n"),
    "CR only": BASE.replace("\n", "\r"),
    "no final newline": BASE.rstrip("\n"),
    "padded value": f"{HEADER}\n2025-01-05, 4 \n2025-01-12,5\n",
    "blank line between rows": f"{HEADER}\n2025-01-05,4\n\n2025-01-12,5\n",
}


@pytest.mark.parametrize("layout", list(ACCEPTED))
def test_accepted_variations_read_the_same_values(tmp_path: Path, layout: str) -> None:
    assert parse(tmp_path, ACCEPTED[layout]) == [("2025-01-05", 4), ("2025-01-12", 5)]


REJECTED: dict[str, tuple[str | bytes, str]] = {
    "UTF-16": (BASE.encode("utf-16"), "not UTF-8"),
    "Latin-1": ("Week,café: (United States)\n2025-01-05,4\n".encode("latin-1"), "UTF-8"),
    "tab separated": (BASE.replace(",", "\t"), "not a recognised"),
    "semicolon separated": (BASE.replace(",", ";"), "not a recognised"),
    "lower-case period word": (BASE.replace("Week", "week"), "not a recognised"),
    "other first column": (BASE.replace("Week", "Time"), "not a recognised"),
    "other preamble line": ("Interest over time\n" + BASE, "not a recognised"),
    "trailing empty column": (f"{HEADER},\n2025-01-05,4,\n", "search term"),
    "extra flag column": (f"{HEADER},isPartial\n2025-01-05,4,false\n", "search term"),
    "two countries": (f"{HEADER},b: (Canada)\n2025-01-05,4,5\n", "geography is CA"),
    "region": ("Week,a: (California)\n2025-01-05,4\n", "not a recognised country"),
    "spaced <1": (f"{HEADER}\n2025-01-05,< 1\n", "0 to 100"),
    "decimal": (f"{HEADER}\n2025-01-05,45.0\n", "0 to 100"),
    "percent sign": (f"{HEADER}\n2025-01-05,45%\n", "0 to 100"),
    "full-width digit": (f"{HEADER}\n2025-01-05,{chr(0xFF14)}\n", "0 to 100"),
    "missing value": (f"{HEADER}\n2025-01-05,\n", "is empty \\(missing value\\)"),
    "missing date": (f"{HEADER}\n,4\n", "YYYY-MM-DD"),
    "slash date": (f"{HEADER}\n1/5/2025,4\n", "YYYY-MM-DD"),
    "timestamp": ("Day,a: (United States)\n2025-01-01T05,4\n", "YYYY-MM-DD"),
    "month with a day": ("Month,a: (United States)\n2025-01-01,4\n", "YYYY-MM"),
    "repeated date": (f"{HEADER}\n2025-01-05,4\n2025-01-05,5\n", "repeats the previous date"),
    "date repeated later": (
        f"{HEADER}\n{ROWS}\n2025-01-05,6\n",
        "dates must increase, without repeats",
    ),
    "descending dates": (f"{HEADER}\n2025-01-12,4\n2025-01-05,5\n", "must increase"),
    "short row": (f"{HEADER},b: (United States)\n2025-01-05,4\n", "expected 3 fields"),
    "footer note": (f"{HEADER}\n{ROWS}\nNote: partial\n", "expected 2 fields"),
    "second section": (f"{HEADER}\n{ROWS}\n\nRegion,a\nTexas,5\n", "YYYY-MM-DD"),
    "repeated header": (f"{HEADER}\n{ROWS}\n{HEADER}\n", "YYYY-MM-DD"),
}


@pytest.mark.parametrize("layout", list(REJECTED))
def test_other_layouts_are_rejected_not_guessed(tmp_path: Path, layout: str) -> None:
    content, message = REJECTED[layout]
    with pytest.raises(ImportRejectedError, match=message):
        parse(tmp_path, content)


@pytest.mark.parametrize("term", ["a: b", "a (b)", "café"])
def test_punctuation_and_accents_in_terms(tmp_path: Path, term: str) -> None:
    content = f"Week,{term}: (United States)\n2025-01-05,4\n"
    parsed = parse_google_trends(
        read_csv_file(write_file(tmp_path, content)), country="US", collected_on=COLLECTED
    )
    assert parsed.measurements[0].keyword == term


# ---------------------------------------------------------------- the dry run


def check(tmp_path: Path, content: str | bytes) -> object:
    path = write_file(tmp_path, content)
    return check_trends_export(path, country="US", collected_on="2026-01-15")


def test_report_counts_values_per_term(tmp_path: Path) -> None:
    content = (
        "Category: All categories\n\nWeek,x: (United States),y: (United States)\n"
        "2025-01-05,40,<1\n2025-01-12,0,7\n2025-01-26,3,<1\n"
    )
    result = check_trends_export(
        write_file(tmp_path, content), country="US", collected_on="2026-01-15"
    )
    export = result.accepted
    assert export is not None
    assert result.errors == ()
    assert (export.period_column, export.preamble_lines, export.data_rows) == ("Week", 1, 3)
    assert (str(export.first_date), str(export.last_date)) == ("2025-01-05", "2025-02-01")
    assert export.gaps == 1
    assert [(t.numeric, t.zeros, t.below_one) for t in export.terms] == [(3, 1, 0), (1, 0, 2)]
    assert result.facts.shape[:4] == (
        "'Category:' text",
        "(blank)",
        "'Week' | text ending ': (United States)' | text ending ': (United States)'",
        "digits like 9999-99-99 | whole number | '<1'",
    )


@pytest.mark.parametrize(
    ("period", "values", "gaps"),
    [
        ("Day", "2025-01-01,1\n2025-01-02,1\n2025-01-04,1", 1),
        ("Week", "2025-01-05,1\n2025-01-12,1", 0),
        ("Month", "2024-11,1\n2024-12,1\n2025-01,1\n2025-03,1", 1),
        ("Day", "2025-01-01,<1\n2025-01-02,5", 0),
    ],
)
def test_report_counts_gaps(tmp_path: Path, period: str, values: str, gaps: int) -> None:
    content = f"{period},a: (United States)\n{values}\n"
    result = check_trends_export(
        write_file(tmp_path, content), country="US", collected_on="2026-01-15"
    )
    assert result.accepted is not None
    assert result.accepted.gaps == gaps


@pytest.mark.parametrize(
    ("content", "encoding", "endings"),
    [
        (BASE.encode(), "UTF-8", "LF"),
        (b"\xef\xbb\xbf" + BASE.encode(), "UTF-8 with a byte-order mark", "LF"),
        (BASE.replace("\n", "\r\n").encode(), "UTF-8", "CRLF"),
        (BASE.replace("\n", "\r").encode(), "UTF-8", "CR"),
        (BASE.replace("\n", "\r\n", 1).encode(), "UTF-8", "CRLF and LF"),
        (BASE.rstrip("\n").replace("\n", " ").encode(), "UTF-8", "none"),
        (BASE.encode("utf-16"), "UTF-16 (not accepted)", "LF"),
        ("café\n".encode("latin-1"), "not UTF-8 (not accepted)", "LF"),
    ],
)
def test_report_describes_encoding_and_line_endings(
    tmp_path: Path, content: bytes, encoding: str, endings: str
) -> None:
    path = write_file(tmp_path, content)
    facts = check_trends_export(path, country="US", collected_on="2026-01-15").facts
    assert (facts.encoding, facts.line_endings) == (encoding, endings)
    assert facts.size_bytes == len(content)


PRIVATE_TERM = "zebrasecret"
TERM = PRIVATE_TERM
LEAK_ATTEMPTS: dict[str, str | bytes] = {
    "accepted": f"Category: {TERM}\n\nWeek,{TERM}: (United States)\n2025-01-05,87\n",
    "private geography": f"Week,a: ({TERM})\n2025-01-05,87\n",
    "unknown first column": f"Time,{TERM},{TERM} two\n2025-01-05,87,87\n",
    "free text first": f"{TERM} report 87\nTOP,87\n{TERM},87\n",
    "text in values": f"Week,{TERM}: (United States)\n{TERM},{TERM}\n2025-01-05,{TERM}87\n",
    "bad value": f"Week,{TERM}: (United States)\n2025-01-05,87x\n",
    "other country": f"Week,{TERM}: (Canada)\n2025-01-05,87\n",
    "duplicate term": f"Week,{TERM}: (United States),{TERM}: (United States)\n2025-01-05,87,87\n",
    "term too long": f"Week,{TERM * 12}: (United States)\n2025-01-05,87\n",
    "not a term column": f"Week,{TERM}\n2025-01-05,87\n",
    "ragged": f"Week,{TERM}: (United States)\n2025-01-05,87,{TERM}\n",
    "unclosed quote": f'Week,"{TERM}\n2025-01-05,87\n',
    "semicolons": f"Week;{TERM}\n2025-01-05;87\n",
    "tabs": f"Week\t{TERM}\n2025-01-05\t87\n",
    "UTF-16": f"Week,{TERM}: (United States)\n2025-01-05,87\n".encode("utf-16"),
    "control character": f"Category: {TERM}\x01\n\nWeek,a: (United States)\n2025-01-05,87\n",
    "numbers as terms": "Week,8787 8787,87\n87,87,87\n",
}


@pytest.mark.parametrize("name", list(LEAK_ATTEMPTS))
def test_command_output_never_repeats_terms_or_values(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], name: str
) -> None:
    path = write_file(tmp_path, LEAK_ATTEMPTS[name], "export.csv")
    _, out, err = run(
        capsys, "import", "trends-check", "--file", str(path), "--country", "US",
        "--collected-on", "2026-01-15",
    )  # fmt: skip
    printed = out + err
    assert "Parser result:" in printed
    assert PRIVATE_TERM not in printed.casefold()
    without_size = re.sub(r"Size: +[0-9]+ bytes", "", printed)
    assert not re.search(r"(?<![0-9])(87|8787)(?![0-9])", without_size)


def test_report_names_the_column_by_position(tmp_path: Path) -> None:
    content = f"Week,a: (United States),{PRIVATE_TERM}: (United States)\n2025-01-05,1,x\n"
    result = check_trends_export(
        write_file(tmp_path, content), country="US", collected_on="2026-01-15"
    )
    assert result.errors == ("row 2, column 3: must be a whole number from 0 to 100, or <1",)


def test_command_needs_no_database_and_creates_none(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = write_file(tmp_path, BASE)
    target = tmp_path / "never.db"
    code, out, _ = run(
        capsys, "--db", str(target), "import", "trends-check", "--file", str(path),
        "--country", "US",
    )  # fmt: skip
    assert code == 0
    assert "Parser result: ACCEPTED" in out
    assert "does NOT show that the values were read correctly" in out
    assert not target.exists()


def test_command_leaves_an_existing_database_alone(
    tmp_path: Path, database: Database, capsys: pytest.CaptureFixture[str]
) -> None:
    make_project(database)
    before = dump(database)
    path = write_file(tmp_path, BASE)
    code, _, _ = run(
        capsys, "--db", str(database.path), "import", "trends-check", "--file", str(path),
        "--country", "US",
    )  # fmt: skip
    assert code == 0
    assert dump(database) == before


def test_rejection_exits_with_an_error(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    path = write_file(tmp_path, "nonsense\n")
    code, out, err = run(capsys, "import", "trends-check", "--file", str(path), "--country", "US")
    assert code == 1
    assert "Parser result: REJECTED, 1 problem(s)" in out
    assert "did not accept" in err


def test_long_reports_are_shortened(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    content = f"{HEADER}\n" + "x,1\n" * 30
    path = write_file(tmp_path, content)
    _, out, _ = run(capsys, "import", "trends-check", "--file", str(path), "--country", "US")
    assert "REJECTED, 30 problem(s)" in out
    assert "... and 10 more" in out
    assert out.count("must be a date") == 20
    assert "9: " not in out  # only the leading lines are described


def test_wide_and_oversized_files(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    wide = "Week," + ",".join(f"t{n}: (United States)" for n in range(12)) + "\n"
    path = write_file(tmp_path, wide)
    shape = check_trends_export(path, country="US", collected_on=None).facts.shape
    assert shape[0].endswith("... 13 cells in all")
    monkeypatch.setattr(csv_table, "MAX_FILE_BYTES", 16)
    result = check_trends_export(path, country="US", collected_on=None)
    assert result.accepted is None
    assert "larger than" in result.errors[0]


@pytest.mark.parametrize(
    ("extra", "message"),
    [
        (["--country", "XX"], "country code"),
        (["--country", "US", "--collected-on", "0"], "YYYY-MM-DD"),
        (["--country", "US", "--collected-on", "2025-01-01"], "after the collection date"),
    ],
)
def test_command_validates_its_options(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], extra: list[str], message: str
) -> None:
    path = write_file(tmp_path, BASE)
    code, out, err = run(capsys, "import", "trends-check", "--file", str(path), *extra)
    assert code == 1
    assert message in out + err


def test_missing_file_is_a_readable_error(tmp_path: Path) -> None:
    with pytest.raises(InputError, match="Cannot read"):
        check_trends_export(tmp_path / "absent.csv", country="US", collected_on=None)


# ---------------------------------------------------------------- new import output


def test_command_line_shows_provenance_and_accepts_a_reason(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    from tests.test_cli_and_config import CREATE

    content = (
        "keyword,search_volume,country,period_start,period_end\nx,1,US,2025-01-01,2025-02-01\n"
    )
    first = write_file(tmp_path, content, "a.csv")
    second = write_file(tmp_path, content.replace("\n", "\r\n"), "b.csv")
    assert run(capsys, "init-db")[0] == 0
    assert run(capsys, *CREATE)[0] == 0

    def import_file(path: Path, *extra: str) -> tuple[int, str, str]:
        return run(
            capsys, "import", "keywords", "1", "--file", str(path), "--source-type",
            "data_provider", "--title", "t", "--collected-on", "2026-01-15",
            "--country", "US", *extra,
        )  # fmt: skip

    code, out, _ = import_file(first)
    assert code == 0
    for line in (
        "Metric type:             search_volume",
        "Source type:             data_provider",
        "Data origin:             not identified as synthetic (where figures came from cannot",
        "Data fingerprint:        ",
    ):
        assert line in out
    code, _, err = import_file(second)
    assert code == 1
    assert "--allow-same-content" in err
    code, out, _ = import_file(second, "--allow-same-content", "second tool")
    assert code == 0
    assert "Your reason was recorded" in out
    _, listed, _ = run(capsys, "import", "list", "1")
    assert "search_volume from data_provider; data origin: not identified as synthetic" in listed
    assert "Same data as batch 1, imported on purpose: second tool" in listed


def test_command_line_marks_synthetic_imports(capsys: pytest.CaptureFixture[str]) -> None:
    from tests.conftest import SAMPLE_FILE
    from tests.helpers import SAMPLE_TRENDS

    run(capsys, "init-db")
    run(capsys, "samples", "load", "--file", str(SAMPLE_FILE))
    code, out, err = run(
        capsys, "import", "trends", "1", "--file", str(SAMPLE_TRENDS), "--title", "t",
        "--collected-on", "2026-01-15", "--country", "US",
    )  # fmt: skip
    assert code == 0, err
    assert (
        "Data origin:             SYNTHETIC (sample project, marker line, shipped sample figures)"
        in out
    )
    assert "Metric type:             relative_interest" in out
    assert "data origin: SYNTHETIC" in run(capsys, "import", "list", "1")[1]
