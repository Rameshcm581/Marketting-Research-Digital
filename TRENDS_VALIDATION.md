# Validating the Google Trends importer against a real export

## Status

| What | Status |
|------|--------|
| `Time` layout, in the one real export described below | **Parsed correctly against the supplied file** (one-off check) |
| That export compared with the Trends website | **Not done** |
| `Time` layout for other geographies, date ranges, term counts or languages | Not validated |
| `Day` / `Week` / `Month` layout with `term: (Country)` headings | **Never validated.** Kept from Milestone 2; hand-made tests only |

This project does **not** claim to read Google Trends exports in general. The
parser is changed only to match a file that has actually been seen.

## Two different kinds of evidence

| | Check against the genuine export | Automated tests |
|-|----------------------------------|-----------------|
| Input | A genuine Google Trends export supplied by the project owner | A **synthetic** fixture: made-up terms, values from a formula, different dates |
| When | Once, on 2026-11-26, during development | Every test run |
| Repeatable from this repository | **No.** The export is not included | Yes |
| Shows | The importer read that one file correctly | The importer's behaviour for files of this structure |
| Does not show | Anything about other exports | **Anything about what Google produces** |

The genuine export is **not distributed** with this project: Google's terms for
redistributing Trends data have not been reviewed. Its rows and terms are not
reproduced here or anywhere else in the project. A test holds only the file's
SHA-256, so that a copy cannot be added back unnoticed.

## Result of the check against the genuine export

| Check | Result |
|-------|--------|
| Observations | 53 weekly observations |
| Search terms | Two |
| Values imported | 106, all stored as `relative_interest` |
| Comparison with the supplied CSV | All 106 values matched, with none missing or extra. The comparison read the file with Python's `csv` module, not the importer |
| `Time`-based format | Supported |

**Before the change** the importer rejected the file: it expected a `Day`, `Week`
or `Month` column and `term: (Country)` headings.

**Structure observed:** UTF-8 (ASCII) without a byte-order mark; LF line endings;
no final newline; a quoted header, `Time` followed by plain term headings, on the
first line; quoted `YYYY-MM-DD` dates seven days apart; unquoted whole numbers.
It stated no geography, category, search type or units, and had no mark for
unfinished periods.

**Inferred, not stated inside the file:** that each date is the first day of its
week, and that the last week was unfinished at download. Both rest on the date
range suggested by the original file name. The geography also appeared only in the
file name, which the importer never uses to fill it in.

**Still to check on the website** (only the person who downloaded it can):

- [ ] The geography, category and search type selected
- [ ] Whether each heading was a search term or a topic
- [ ] The chart agrees with the exported series, including any that stay at zero
- [ ] At least five weekly values match, including the highest
- [ ] How the website labels a week, and whether it marks the last one as partial

## What the parser accepts today

This describes the parser (`providers/google_trends.py`). It says nothing about
what Google produces. A file is read in one layout or the other, never a mixture.

### `Time` layout

Checked by `tests/test_trends_time_export.py`, using the synthetic fixture.

| Part | Accepted | Rejected |
|------|----------|----------|
| Header | First line (blank lines aside) starting exactly `Time` | A `Category:` line before it; `time`, `Date` |
| Other header cells | Plain terms of 1–100 printable characters, unique ignoring case; other parentheses allowed | None at all, empty, repeated, `term: (X)`, or ending `(<country or Worldwide>)` |
| Dates | `YYYY-MM-DD`, each 7 days after the last, at least two rows; none starting after `--collected-on` | Daily, monthly or gapped data, other formats |
| Geography | `--country`, as given | `time_series_Worldwide_...` file name with another country |

Encodings, separators, values and rows follow the table below.

### `Day`, `Week` and `Month` layout (unvalidated)

Checked by `tests/test_trends_validation.py` and `tests/test_google_trends_import.py`.

| Part | Accepted | Rejected |
|------|----------|----------|
| File | UTF-8, with or without a byte-order mark; up to 5 MB; LF, CRLF or CR | UTF-16, Latin-1 and other encodings; NUL bytes |
| Separator | Comma, with optional quoting | Tab or semicolon |
| Lines before the header | Blank lines and lines starting `Category:` (kept in the source reference) | Any other line |
| First header cell | `Day`, `Week` or `Month`, case-sensitive; spaces and quotes allowed | Any other word, such as `week` (`Time` selects the layout above) |
| Other header cells | `term: (Geography)`; the last `: (` starts the geography. Terms of 1–100 printable characters, unique ignoring case | Any other column, including an empty trailing one |
| Geography | An English country name from the ISO list, `Worldwide`, or the aliases Iran, Russia, South Korea, Taiwan, Turkey and Vietnam. All columns must match `--country` | Regions, cities, codes such as `US`, localised names, mixed countries |
| Dates | `YYYY-MM-DD` (`Day`, `Week`) or `YYYY-MM` (`Month`), strictly increasing; weeks a whole number of weeks apart; none starting after `--collected-on` | Other formats, times of day, repeated or descending dates |
| Gaps between dates | **Accepted silently on import.** `trends-check` counts them | — |
| Values | Whole numbers 0–100 without leading zeros, or exactly `<1` | Empty (missing) cells, `< 1`, decimals, `%`, other text |
| Zero | Stored as 0. It does not support a keyword | — |
| `<1` | Counted, not stored. No number is invented | A file with no numeric value at all |
| Rows | Blank rows skipped; at most 50,000 values | Rows with too few or too many fields, footers, a second table |

Any single problem rejects the whole file and nothing is written.

## Procedure

### 1. Get the export

Use this for any kind of export not yet validated.
Download the time-series ("Interest over time") CSV yourself from the Google Trends website.
**Do not open and save it in a spreadsheet**, which can change dates, encoding and
line endings. Keep the original outside this project folder. Note the date you
downloaded it, the country, the date range and the number of terms, but do not
share the page address: it contains your search terms.

### 2. Run the dry run

```bash
uv run pr-assistant import trends-check --file /path/to/export.csv \
  --country US --collected-on 2026-11-26
```

It needs no database and saves nothing. It reports the size, encoding, line
endings, the **kind** of each cell in the first 8 lines, and either per-term counts
(numbers, zeros, `<1`), the date range and gaps, or the reasons for rejection.

It does not print search terms, cell text or values. It does print the file's size
and shape, the date range if accepted, and recognised country names. **Read the
output before sharing it.**

### 3. If it is rejected

Record the output below. Do not edit the file to make it pass. The shape report is
usually enough to see the difference. If it is not, describe the structure as in
step 6; do not add the file to this repository.

### 4. If it is accepted, check that it was read correctly

Acceptance only means the layout could be parsed. Import into a **new, throwaway
database**, using a **real** (not sample) project. Figures imported into a sample
project become sample-project history in that database.

```bash
uv run pr-assistant --db /tmp/trends-check.db init-db
uv run pr-assistant --db /tmp/trends-check.db project create ...   # see README
uv run pr-assistant --db /tmp/trends-check.db import trends 1 --file /path/to/export.csv \
  --title "Validation" --collected-on 2026-11-26 --country US
uv run pr-assistant --db /tmp/trends-check.db evidence list 1
```

Open the original in a plain text editor and compare. Tick only what you checked:

- [ ] Every search term appears, spelled as exported
- [ ] The country is the one you chose on the website
- [ ] First and last periods match the file; weekly rows cover 7 days and monthly
      rows a whole month. Check on the website what the dates label (week start or
      end): **the importer assumes the date is the first day of the period**
- [ ] The number of data rows matches the file
- [ ] At least five values match, including the highest, a `0` and a `<1` if present
- [ ] Skipped values equal the number of `<1` cells
- [ ] Missing values, if the website shows any, were not turned into numbers
- [ ] Importing the same file again is refused

### 5. Repeat for the variations you use

One term; several terms; `Worldwide`; a short range (daily), a year (often weekly)
and several years (often monthly); a rarely searched term (zeros and `<1`); a
non-English website language, if you use one. The granularity Google chooses for a
range is not assumed here: record what you get.

### 6. Testing a new structure

**Do not add a real export to this repository**, redacted or not, unless Google's
terms for redistributing Trends data have first been reviewed. Keep real exports
outside the project folder.

To cover a structure you have seen:

1. Write down the structure only: headings' form, date format and spacing, quoting,
   encoding, line endings and any extra lines.
2. Create a **synthetic** file with that structure: made-up terms, generated values
   and different dates. Do not copy rows from the real file.
3. Name it so it is obviously synthetic, for example
   `tests/fixtures/google_trends/synthetic_<structure>.csv`.
4. CSV files are ignored by Git on purpose. Add one `!` line to `.gitignore` naming
   exactly that file, and the same line to the approved list in
   `tests/test_repository_hygiene.py`. `.gitattributes` keeps its bytes unchanged.
5. Record the comparison with the real file here, separately from the automated
   tests.

## Results

| Date | Variation | `trends-check` | Compared with file | Compared with website |
|------|-----------|----------------|--------------------|-----------------------|
| 2026-11-26 | `Time`, weekly, 53 observations, 2 terms | Accepted | All 106 values match | **Not done** |
