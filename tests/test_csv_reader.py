from pathlib import Path

import pytest

from publishing_research.errors import ImportRejectedError, InputError
from publishing_research.providers import csv_table
from publishing_research.providers.csv_table import read_csv_file, read_table
from tests.helpers import write_file


def table(text: str, header_row: int = 1) -> csv_table.Table:
    return read_table(text, header_row=header_row)


def test_cells_stay_text_and_are_trimmed() -> None:
    result = table("a,b,c\n 007 ,NA,\n")
    assert result.header == ("a", "b", "c")
    assert result.rows[0].values == ("007", "NA", "")


@pytest.mark.parametrize("newline", ["\n", "\r\n"])
def test_row_numbers_match_a_spreadsheet_even_with_blank_lines(newline: str) -> None:
    result = table(newline.join(["a,b", "1,2", "", ",", "3,4", "", ""]))
    assert [(row.number, row.values) for row in result.rows] == [(2, ("1", "2")), (5, ("3", "4"))]


def test_quoted_commas_and_line_breaks_stay_in_one_row() -> None:
    result = table('a,b\n"x, y","line one\nline two"\nz,w\n')
    assert result.rows[0].values == ("x, y", "line one\nline two")
    assert result.rows[1].number == 3


def test_every_ragged_row_is_reported() -> None:
    with pytest.raises(ImportRejectedError) as caught:
        table("a,b,c\n1,2\n1,2,3\n1,2,3,4\n")
    assert [(e.row, e.message) for e in caught.value.errors] == [
        (2, "expected 3 fields but found 2"),
        (4, "expected 3 fields but found 4"),
    ]


def test_a_longer_first_data_row_is_not_silently_realigned() -> None:
    # Pandas would otherwise treat the extra first value as a row label.
    with pytest.raises(ImportRejectedError, match="expected 2 fields"):
        table("a,b\n1,2,3\n")


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ('a,b\n"1,2\n', "malformed"),
        ('a,b\n"1"x,2\n', "malformed"),
        ("a,b\n", "no data rows"),
        ("\na,b\n1,2\n", "header row is missing"),
    ],
)
def test_malformed_tables_are_rejected(text: str, message: str) -> None:
    with pytest.raises(ImportRejectedError, match=message):
        table(text)


def test_too_many_rows(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(csv_table, "MAX_MEASUREMENTS", 2)
    with pytest.raises(ImportRejectedError, match="more than 2"):
        table("a\n1\n2\n3\n")


@pytest.mark.parametrize(
    ("content", "message"),
    [
        (b"", "empty"),
        (b"  \n \n", "empty"),
        ("a,b\n".encode("utf-16"), "UTF-8"),
        (b"a,b\n\xff,1\n", "UTF-8"),
        (b"a,b\n1\x00,2\n", "NUL"),
    ],
)
def test_unusable_files_are_rejected(tmp_path: Path, content: bytes, message: str) -> None:
    with pytest.raises(ImportRejectedError, match=message):
        read_csv_file(write_file(tmp_path, content))


def test_size_limit(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(csv_table, "MAX_FILE_BYTES", 8)
    with pytest.raises(ImportRejectedError, match="larger than"):
        read_csv_file(write_file(tmp_path, "a,b\n1,2\n3,4\n"))


def test_missing_file(tmp_path: Path) -> None:
    with pytest.raises(InputError, match="Cannot read"):
        read_csv_file(tmp_path / "absent.csv")


def test_checksum_covers_exact_bytes_and_bom_is_removed(tmp_path: Path) -> None:
    plain = read_csv_file(write_file(tmp_path, "a,b\n1,2\n", "one.csv"))
    renamed = read_csv_file(write_file(tmp_path, "a,b\n1,2\n", "two.csv"))
    with_bom = read_csv_file(write_file(tmp_path, b"\xef\xbb\xbfa,b\n1,2\n", "three.csv"))
    assert plain.checksum == renamed.checksum != with_bom.checksum
    assert with_bom.text == "a,b\n1,2\n"
    assert not plain.is_synthetic
    assert plain.first_row == 1


@pytest.mark.parametrize(
    "marker",
    [
        "# SYNTHETIC SAMPLE DATA - test",
        '"# SYNTHETIC SAMPLE DATA, quoted"',
        "# SYNTHETIC SAMPLE DATA,,,",  # re-saved by a spreadsheet
    ],
)
def test_synthetic_marker_is_detected_and_keeps_row_numbers(tmp_path: Path, marker: str) -> None:
    file = read_csv_file(write_file(tmp_path, f"﻿{marker}\r\na,b\r\n1,2\r\n"))
    assert file.is_synthetic
    assert read_table(file.text, header_row=file.first_row).rows[0].number == 3
