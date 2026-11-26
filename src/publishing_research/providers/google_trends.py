"""Parser for a Google Trends time-series CSV that the user downloaded.

Two layouts are read. They are never mixed, and anything else is rejected.

1. "Time" layout. Its structure was checked against one real export (see
   TRENDS_VALIDATION.md). The example below is made up:

       "Time","first term","second term"
       "2024-01-07",20,0

   Headings are plain search terms. The file names no geography, so the caller's
   country is used. Only weekly data has been seen, so rows must be 7 days apart.

2. "Day", "Week" or "Month" layout. NOT checked against any real export. A
   "Category:" line and blank lines may come first:

       Category: All categories

       Week,first term: (United States),second term: (United States)
       2025-01-05,45,<1

Values are RELATIVE INTEREST: each is scaled against the highest point in that one
export. They are not numbers of searches and cannot be compared between exports.
"""

import calendar
import re
from datetime import date, timedelta

import pycountry

from publishing_research.domain.base import WORLDWIDE, normalise_line, parse_iso_date
from publishing_research.domain.enums import EvidenceClassification, MetricKind
from publishing_research.domain.imports import MetricRow, ParsedImport
from publishing_research.domain.keyword import keyword_key
from publishing_research.domain.project import MAX_KEYWORD_LENGTH
from publishing_research.errors import ImportRejectedError, RowError
from publishing_research.providers.csv_table import (
    MAX_MEASUREMENTS,
    MAX_ROW_ERRORS,
    CsvFile,
    Table,
    read_table,
    reject,
)

METHOD_NOTE = (
    "Relative interest reported by Google Trends, scaled against the highest point in this "
    "export. It is not search volume and cannot be compared with other exports."
)
TIME_COLUMN = "Time"
PERIOD_COLUMNS = (TIME_COLUMN, "Day", "Week", "Month")
_TERM_COLUMN = re.compile(r"(?P<term>.+): \((?P<geography>.+)\)")
_VALUE = re.compile(r"100|[1-9]?[0-9]")
_MONTH = re.compile(r"[0-9]{4}-[0-9]{2}")
_PARENTHESISED_END = re.compile(r".*\((?P<label>[^()]+)\)")
# The file name observed on a Worldwide export. Used only to catch a contradiction
# with --country: geography is never taken from a file name.
_WORLDWIDE_FILE_NAME = re.compile(r"time_series_Worldwide_[0-9]{8}-[0-9]{4}_[0-9]{8}-[0-9]{4}")
ZERO_NOTE = " A 0 is a relative figure, not a count: it does not show that there were no searches."
INCOMPLETE_NOTE = (
    " This period had not ended before the collection date, so the value may be incomplete."
)
# Names Google may use that differ from the ISO list.
_GEOGRAPHY_ALIASES = {
    "iran": "IR",
    "russia": "RU",
    "south korea": "KR",
    "taiwan": "TW",
    "turkey": "TR",
    "vietnam": "VN",
}


def geography_code(label: str) -> str | None:
    """ISO code for a country name. Regions, cities and unknown names give None."""
    wanted = label.strip().casefold()
    if wanted == "worldwide":
        return WORLDWIDE
    if wanted in _GEOGRAPHY_ALIASES:
        return _GEOGRAPHY_ALIASES[wanted]
    for country in pycountry.countries:
        names = (getattr(country, a, "") for a in ("name", "common_name", "official_name"))
        if any(wanted == name.casefold() for name in names if name):
            return str(country.alpha_2)
    return None


def _split_preamble(file: CsvFile) -> tuple[str, int, list[str]]:
    """Return the table text, the header's row number and the preamble lines kept."""
    lines = file.text.splitlines(keepends=True)
    kept: list[str] = []
    for index, line in enumerate(lines):
        stripped = line.strip().strip(",").strip('"')
        first_cell = line.lstrip('"').split(",")[0].strip().strip('"')
        if first_cell in PERIOD_COLUMNS:
            if first_cell == TIME_COLUMN and kept:
                raise reject(
                    "not a recognised Google Trends layout: a 'Time' header has not been seen "
                    "with a 'Category:' line before it",
                    file.first_row + index,
                )
            return "".join(lines[index:]), file.first_row + index, kept
        if stripped.startswith("Category:"):
            try:
                kept.append(normalise_line(stripped))
            except ValueError as exc:
                raise reject(f"the Category line {exc}", file.first_row + index) from exc
        elif stripped:
            break
    raise reject(
        "not a recognised Google Trends 'Interest over time' export: expected a header "
        "starting with Time, or with Day, Week or Month optionally after a 'Category:' line"
    )


def _terms(table: Table, country: str) -> list[tuple[str, str]]:
    """(term, geography label) per value column; all must match the stated country."""
    errors: list[RowError] = []
    terms: list[tuple[str, str]] = []
    seen: set[str] = set()
    for column in table.header[1:]:
        match = _TERM_COLUMN.fullmatch(column)
        if match is None:
            message = "must be written as 'search term: (Country)'"
        else:
            term = " ".join(match["term"].split())
            code = geography_code(match["geography"])
            if not term or len(term) > MAX_KEYWORD_LENGTH or not term.isprintable():
                message = f"the term must be 1 to {MAX_KEYWORD_LENGTH} printable characters"
            elif code is None:
                message = (
                    f"geography '{match['geography']}' is not a recognised country or "
                    "'Worldwide'; export country-level data with English labels"
                )
            elif code != country:
                message = f"geography is {code} but you gave --country {country}"
            elif keyword_key(term) in seen:
                message = "this term appears in more than one column"
            else:
                seen.add(keyword_key(term))
                terms.append((term, match["geography"]))
                continue
        errors.append(RowError(message, table.header_row, column))
    if len(table.header) < 2:
        errors.append(RowError("there is no search term column", table.header_row))
    if errors:
        raise ImportRejectedError(errors)
    return terms


def _plain_term_problem(heading: str, term: str) -> str | None:
    if not term:
        return "the heading is empty; every column after 'Time' must name a search term"
    if len(term) > MAX_KEYWORD_LENGTH or not term.isprintable():
        return f"the term must be 1 to {MAX_KEYWORD_LENGTH} printable characters"
    ending = _PARENTHESISED_END.fullmatch(heading)
    if _TERM_COLUMN.fullmatch(heading) or (ending and geography_code(ending["label"])):
        return (
            "not a recognised Google Trends layout: a 'Time' export has plain search term "
            "headings, but this one also names a geography"
        )
    return None


def _plain_terms(table: Table) -> list[str]:
    """The search term of each value column of a 'Time' export."""
    errors: list[RowError] = []
    terms: list[str] = []
    seen: set[str] = set()
    for position, column in enumerate(table.header[1:], start=2):
        term = " ".join(column.split())
        message = _plain_term_problem(column, term)
        if message is None and keyword_key(term) in seen:
            message = "this term appears in more than one column"
        if message is None:
            seen.add(keyword_key(term))
            terms.append(term)
        else:
            errors.append(RowError(message, table.header_row, column or f"column {position}"))
    if len(table.header) < 2:
        errors.append(RowError("there is no search term column", table.header_row))
    if errors:
        raise ImportRejectedError(errors)
    return terms


def _period(granularity: str, value: str) -> tuple[date, date]:
    if granularity == "Month":
        if not _MONTH.fullmatch(value):
            raise ValueError("must be a month written as YYYY-MM")
        start = parse_iso_date(f"{value}-01")
        return start, start.replace(day=calendar.monthrange(start.year, start.month)[1])
    start = parse_iso_date(value)
    weekly = granularity in ("Week", TIME_COLUMN)
    return start, start + timedelta(days=6) if weekly else start


def parse_google_trends(file: CsvFile, *, country: str, collected_on: date) -> ParsedImport:
    """Validate the whole export. Any error rejects the whole file."""
    text, header_row, preamble = _split_preamble(file)
    table = read_table(text, header_row=header_row)
    granularity = table.header[0]
    plain = granularity == TIME_COLUMN
    if plain:
        # (term, how the evidence describes its geography)
        stated = f"{country}, as given at import; the file names none"
        terms = [(term, stated) for term in _plain_terms(table)]
        if _WORLDWIDE_FILE_NAME.match(file.name) and country != WORLDWIDE:
            raise reject(
                f"the file name says this export is Worldwide, but --country is {country}; "
                "use --country WW. Geography is never taken from the file name"
            )
        if len(table.rows) < 2:
            raise reject(
                "a 'Time' export needs at least two rows to show that it is weekly",
                table.header_row,
            )
    else:
        terms = _terms(table, country)

    errors: list[RowError] = []
    measurements: list[MetricRow] = []
    unstored: list[tuple[str, date, date]] = []
    previous: date | None = None
    after_bad_row = False  # one bad date must not make the next row look wrong too
    incomplete: set[date] = set()  # periods still running on the collection date
    for line in table.rows:
        if len(errors) >= MAX_ROW_ERRORS:
            break
        try:
            start, end = _period(granularity, line.values[0])
            if start > collected_on:
                raise ValueError("starts after the collection date")
            if previous is not None and start == previous:
                raise ValueError("repeats the previous date; dates must increase, without repeats")
            if previous is not None and start < previous:
                raise ValueError("dates must increase, without repeats")
            if previous is not None and granularity == "Week" and (start - previous).days % 7:
                raise ValueError("weekly dates must be whole weeks apart")
            if previous is not None and plain:
                days = (start - previous).days
                if (days % 7) if after_bad_row else (days != 7):
                    raise ValueError(
                        "must be 7 days after the row before; only weekly 'Time' exports "
                        "have been validated"
                    )
        except ValueError as exc:
            errors.append(RowError(str(exc), line.number, granularity))
            after_bad_row = True
            continue
        previous = start
        after_bad_row = False
        running = end >= collected_on  # its last day is not over until the day after
        if running:
            incomplete.add(start)

        for (term, geography), raw, column in zip(
            terms, line.values[1:], table.header[1:], strict=True
        ):
            if raw == "<1":  # no number was given, so none is stored
                unstored.append((term, start, end))
            elif not raw:
                message = "is empty (missing value); must be a whole number from 0 to 100, or <1"
                errors.append(RowError(message, line.number, column))
            elif not _VALUE.fullmatch(raw):
                message = "must be a whole number from 0 to 100, or <1"
                errors.append(RowError(message, line.number, column))
            else:
                measurements.append(
                    MetricRow(
                        row=line.number,
                        keyword=term,
                        metric_kind=MetricKind.RELATIVE_INTEREST,
                        value=int(raw),
                        country=country,
                        period_start=start,
                        period_end=end,
                        classification=EvidenceClassification.REPORTED,
                        method_note=METHOD_NOTE
                        + (ZERO_NOTE if int(raw) == 0 else "")
                        + (INCOMPLETE_NOTE if running else ""),
                        excerpt=(
                            f"Google Trends export row {line.number}: '{term}' = {raw} relative "
                            f"interest ({geography}), {start} to {end}"
                        ),
                    )
                )
        if len(measurements) > MAX_MEASUREMENTS:
            raise reject(f"the file has more than {MAX_MEASUREMENTS} values")
    if errors:
        raise ImportRejectedError(errors)
    if not measurements:
        raise reject("the file has no numeric values")

    below_one = len(unstored)
    notes = ["Values are Google Trends relative interest (0 to 100), NOT search volume."]
    if below_one:
        notes.append(f"{below_one} '<1' value(s) were not stored, because no number was given.")
    zeros = sum(m.value == 0 for m in measurements)
    if zeros:
        notes.append(
            f"{zeros} value(s) are 0. A relative interest of 0 does NOT show that there were "
            "no searches: it can mean interest too low to register against the highest point "
            "in this export, or too little data. Zero does not make a keyword supported by data."
        )
    for term, _ in terms:
        values = [m.value for m in measurements if m.keyword == term]
        if values and not any(values):
            notes.append(
                f"Every stored value for '{term}' is 0. Compare it with the chart on the "
                "Trends website. This is not evidence that nobody searched for it."
            )
    if incomplete:
        starting = ", ".join(str(day) for day in sorted(incomplete))
        notes.append(
            f"The period(s) starting {starting} had not ended before the collection date "
            f"({collected_on}); those values may be incomplete."
        )
    if plain:
        notes.append(
            f"This export names no geography: {country} is recorded because you gave "
            f"--country {country}. It also does not state the category or search type, or "
            "whether a heading is a search term or a topic. Record what you know with "
            "--reference."
        )
    return ParsedImport(
        tuple(measurements),
        data_rows=len(table.rows),
        values_skipped=below_one,
        notes=tuple(notes),
        reference_notes=tuple(preamble),
        unstored=tuple(unstored),
    )
