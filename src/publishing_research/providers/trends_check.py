"""A dry run of the Google Trends parser that is safe to share.

It saves nothing. The report never repeats search terms, cell text or values:
layout lines are described by the *kind* of each cell, and only a few fixed words
and recognised country names are printed literally. Use it to find out what a real
export looks like when the parser rejects it. See TRENDS_VALIDATION.md.
"""

import csv
import io
import itertools
import re
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path

from publishing_research.domain.imports import ParsedImport
from publishing_research.errors import ImportRejectedError, InputError, RowError
from publishing_research.providers import csv_table
from publishing_research.providers.csv_table import CsvFile, read_csv_file
from publishing_research.providers.google_trends import (
    PERIOD_COLUMNS,
    TIME_COLUMN,
    geography_code,
    parse_google_trends,
)

SHAPE_LINES = 8
_KNOWN_WORDS = {"day", "week", "month", "time", "date"}
_NUMERIC_PATTERN = re.compile(r"[0-9][0-9 T:/.+\-]*")
_TERM_SHAPE = re.compile(r".+: \((?P<geography>[^()]+)\)")


@dataclass(frozen=True)
class FileFacts:
    size_bytes: int
    encoding: str
    line_endings: str
    shape: tuple[str, ...]  # one description per leading line


@dataclass(frozen=True)
class TermStats:
    numeric: int  # stored values, zeros included
    zeros: int
    below_one: int


@dataclass(frozen=True)
class AcceptedExport:
    period_column: str
    preamble_lines: int
    data_rows: int
    first_date: date
    last_date: date
    gaps: int  # places where consecutive rows are more than one period apart
    terms: tuple[TermStats, ...]
    geography_in_file: bool  # False: the country given is used and cannot be checked
    unfinished_periods: int  # periods still running on the collection date


@dataclass(frozen=True)
class TrendsCheck:
    facts: FileFacts
    errors: tuple[str, ...]  # why the parser rejected the file, without cell text
    accepted: AcceptedExport | None


def _decode(content: bytes) -> tuple[str, str]:
    """(description, text). Only for describing a file; the parser decodes for itself."""
    if content.startswith((b"\xff\xfe", b"\xfe\xff")):
        return "UTF-16 (not accepted)", content.decode("utf-16", errors="replace")
    try:
        text = content.decode("utf-8-sig")
    except UnicodeDecodeError:
        return "not UTF-8 (not accepted)", content.decode("latin-1")
    marked = content.startswith(b"\xef\xbb\xbf")
    return "UTF-8 with a byte-order mark" if marked else "UTF-8", text


def _line_endings(text: str) -> str:
    crlf = text.count("\r\n")
    found = [
        name
        for name, count in (
            ("CRLF", crlf),
            ("LF", text.count("\n") - crlf),
            ("CR", text.count("\r") - crlf),
        )
        if count
    ]
    return " and ".join(found) or "none"


def _describe_cell(cell: str) -> str:
    value = cell.strip()
    if not value:
        return "empty"
    if value.casefold() in _KNOWN_WORDS:
        return f"'{value}'"
    if value.startswith("Category:"):
        return "'Category:' text"
    if value == "<1":
        return "'<1'"
    if value.isascii() and value.isdigit():
        return "whole number"
    if _NUMERIC_PATTERN.fullmatch(value) and len(value) <= 32:
        return f"digits like {re.sub('[0-9]', '9', value)}"
    term = _TERM_SHAPE.fullmatch(value)
    if term:
        label = term["geography"]
        shown = label if geography_code(label) else "unrecognised label"
        return f"text ending ': ({shown})'"
    return f"other text, {len(value)} characters"


def _describe_line(line: str) -> str:
    if not line.strip():
        return "(blank)"
    try:
        cells = next(csv.reader([line]))
    except csv.Error:
        return "(not readable as comma-separated text)"
    described = " | ".join(_describe_cell(cell) for cell in cells[:8])
    more = f" | ... {len(cells)} cells in all" if len(cells) > 8 else ""
    extras = [
        f"{line.count(mark)} {name}"
        for mark, name in (("\t", "tab(s)"), (";", "semicolon(s)"))
        if mark in line
    ]
    return described + more + (f"  [line contains {', '.join(extras)}]" if extras else "")


def describe_file(path: Path) -> FileFacts:
    try:
        with path.open("rb") as handle:
            content = handle.read(csv_table.MAX_FILE_BYTES + 1)
    except OSError as exc:
        raise InputError(f"Cannot read file {path}: {exc}") from exc
    encoding, text = _decode(content)
    lines = io.StringIO(text, newline=None).read().split("\n")
    if lines and not lines[-1]:
        lines.pop()
    return FileFacts(
        size_bytes=len(content),
        encoding=encoding,
        line_endings=_line_endings(text),
        shape=tuple(_describe_line(line) for line in lines[:SHAPE_LINES]),
    )


def _header_cells(file: CsvFile) -> list[str]:
    for line in file.text.splitlines():
        cells = [cell.strip() for cell in next(csv.reader([line]), [])]
        if cells and cells[0] in PERIOD_COLUMNS:
            return cells
    return []


def _safe_error(error: RowError, header: Sequence[str]) -> str:
    """Describe an error without repeating a search term or a column heading."""
    column = error.column
    if column is not None and column not in PERIOD_COLUMNS:
        column = f"column {header.index(column) + 1}" if column in header else "a column"
    message = re.sub(r"geography '.*' is not", "the geography label is not", error.message)
    parts = []
    if error.row is not None:
        parts.append(f"row {error.row}")
    if column is not None:
        parts.append(column)
    return f"{', '.join(parts)}: {message}" if parts else message


def _count_gaps(period_column: str, starts: Sequence[date]) -> int:
    def follows(earlier: date, later: date) -> bool:
        if period_column == "Month":
            return (later.year * 12 + later.month) - (earlier.year * 12 + earlier.month) == 1
        weekly = period_column in ("Week", TIME_COLUMN)
        return later - earlier == timedelta(days=7 if weekly else 1)

    return sum(not follows(a, b) for a, b in itertools.pairwise(starts))


def _summarise(parsed: ParsedImport, header: Sequence[str], collected_on: date) -> AcceptedExport:
    terms = [" ".join(cell.rsplit(": (", 1)[0].split()) for cell in header[1:]]
    stored: Counter[str] = Counter(row.keyword for row in parsed.measurements)
    zeros: Counter[str] = Counter(row.keyword for row in parsed.measurements if row.value == 0)
    below: Counter[str] = Counter(term for term, _, _ in parsed.unstored)
    starts = sorted(
        {row.period_start for row in parsed.measurements}
        | {start for _, start, _ in parsed.unstored}
    )
    ends = [row.period_end for row in parsed.measurements] + [end for _, _, end in parsed.unstored]
    periods = {(row.period_start, row.period_end) for row in parsed.measurements} | {
        (start, end) for _, start, end in parsed.unstored
    }
    return AcceptedExport(
        geography_in_file=header[0] != TIME_COLUMN,
        unfinished_periods=sum(end >= collected_on for _, end in periods),
        period_column=header[0],
        preamble_lines=len(parsed.reference_notes),
        data_rows=parsed.data_rows,
        first_date=starts[0],
        last_date=max(ends),
        gaps=_count_gaps(header[0], starts),
        terms=tuple(TermStats(stored[t], zeros[t], below[t]) for t in terms),
    )


def check_export(path: Path, *, country: str, collected_on: date) -> TrendsCheck:
    """Run the real parser and describe the outcome. Nothing is saved."""
    facts = describe_file(path)
    header: list[str] = []
    try:
        file = read_csv_file(path)
        header = _header_cells(file)
        parsed = parse_google_trends(file, country=country, collected_on=collected_on)
    except ImportRejectedError as exc:
        return TrendsCheck(facts, tuple(_safe_error(e, header) for e in exc.errors), None)
    return TrendsCheck(facts, (), _summarise(parsed, header, collected_on))
