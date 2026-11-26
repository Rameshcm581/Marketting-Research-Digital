"""Safe CSV reading with Pandas.

Every cell is read as text, so Pandas never guesses a type; each parser validates
values itself. Row numbers match a spreadsheet: the first line is row 1.
"""

import csv
import hashlib
import io
from dataclasses import dataclass
from pathlib import Path

import pandas as pd

from publishing_research.errors import ImportRejectedError, InputError, RowError

MAX_FILE_BYTES = 5 * 1024 * 1024
MAX_MEASUREMENTS = 50_000
MAX_ROW_ERRORS = 1_000
SYNTHETIC_MARKER = "# SYNTHETIC SAMPLE DATA"


@dataclass(frozen=True)
class CsvFile:
    name: str
    checksum: str  # SHA-256 of the exact bytes
    text: str  # without the synthetic marker line
    first_row: int  # spreadsheet row number of the first line of `text`
    is_synthetic: bool


@dataclass(frozen=True)
class TableRow:
    number: int
    values: tuple[str, ...]


@dataclass(frozen=True)
class Table:
    header_row: int
    header: tuple[str, ...]
    rows: tuple[TableRow, ...]  # blank rows are left out


def reject(message: str, row: int | None = None, column: str | None = None) -> ImportRejectedError:
    return ImportRejectedError([RowError(message, row, column)])


def read_csv_file(path: Path) -> CsvFile:
    try:
        with path.open("rb") as handle:
            content = handle.read(MAX_FILE_BYTES + 1)
    except OSError as exc:
        raise InputError(f"Cannot read file {path}: {exc}") from exc
    if len(content) > MAX_FILE_BYTES:
        raise reject(f"the file is larger than {MAX_FILE_BYTES // (1024 * 1024)} MB")
    try:
        text = content.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise reject("the file is not UTF-8 text; save it as CSV UTF-8") from exc
    if "\x00" in text:
        raise reject("the file contains NUL bytes; save it as CSV UTF-8")

    first_line, _, rest = text.partition("\n")
    synthetic = first_line.lstrip('"').startswith(SYNTHETIC_MARKER)
    if synthetic:
        text = rest
    if not text.strip():
        raise reject("the file is empty")
    return CsvFile(
        name=path.name,
        checksum=hashlib.sha256(content).hexdigest(),
        text=text,
        first_row=2 if synthetic else 1,
        is_synthetic=synthetic,
    )


def _check_shape(text: str, header_row: int) -> list[bool]:
    """Reject ragged rows, and report which records are blank.

    Pandas fills short rows with empty cells without saying so, which could move a
    value into the wrong column unnoticed.
    """
    errors: list[RowError] = []
    blank: list[bool] = []
    width = 0
    try:
        for index, record in enumerate(csv.reader(io.StringIO(text, newline=""), strict=True)):
            is_blank = not any(cell.strip() for cell in record)
            if index == 0:
                if is_blank:
                    raise reject("the header row is missing", header_row)
                width = len(record)
            blank.append(is_blank)
            if not is_blank and len(record) != width and len(errors) < MAX_ROW_ERRORS:
                errors.append(
                    RowError(f"expected {width} fields but found {len(record)}", header_row + index)
                )
    except csv.Error as exc:
        raise reject(f"the CSV is malformed: {exc}", header_row + len(blank)) from exc
    if errors:
        raise ImportRejectedError(errors)
    if not blank:
        raise reject("the header row is missing", header_row)
    return blank


def read_table(text: str, *, header_row: int) -> Table:
    """Read text whose first line is the header."""
    blank = _check_shape(text, header_row)
    try:
        frame = pd.read_csv(
            io.StringIO(text, newline=""),
            header=None,  # keeps duplicate column names visible
            dtype=str,
            keep_default_na=False,
            na_filter=False,
            skip_blank_lines=False,
        )
    except (pd.errors.ParserError, ValueError) as exc:
        raise reject(f"the CSV is malformed: {exc}") from exc
    if len(frame) != len(blank):
        raise reject("the CSV could not be read consistently; check quotes and line endings")

    records = frame.itertuples(index=False, name=None)
    header = tuple(str(cell).strip() for cell in next(records))
    rows = tuple(
        TableRow(header_row + index, tuple(str(cell).strip() for cell in record))
        for index, record in enumerate(records, start=1)
        if not blank[index]
    )
    if not rows:
        raise reject("the file has no data rows")
    if len(rows) > MAX_MEASUREMENTS:
        raise reject(f"the file has more than {MAX_MEASUREMENTS} data rows")
    return Table(header_row, header, rows)
