# Digital Publishing Market Research Assistant

A local, evidence-based tool for judging niches for coloring books, activity books,
educational ebooks and printables.

**Current state: Milestone 2** (keyword research and CSV imports), including a
hardening pass on import provenance and duplicates. It manages
research projects, sources and evidence, suggests keywords with fixed rules, and
imports keyword figures you supply. It does **not** yet research markets, analyse
competitors or customers, score niches, produce reports or have a dashboard. It
makes no network or LLM calls.

| Document | Contents |
|----------|----------|
| [PROJECT_SPEC.md](PROJECT_SPEC.md) | Requirements and rules |
| [ARCHITECTURE.md](ARCHITECTURE.md) | Design and decisions |
| [DEVELOPMENT_PLAN.md](DEVELOPMENT_PLAN.md) | Milestones and exit criteria |
| [DATABASE_SCHEMA.md](DATABASE_SCHEMA.md) | Tables and migrations |
| [AUDIT.md](AUDIT.md) | How to check stored records, without changing them |
| [TRENDS_VALIDATION.md](TRENDS_VALIDATION.md) | Which Trends exports have been validated, and how to check others |

## Setup

Needs Python 3.12 or later and [uv](https://docs.astral.sh/uv/).

```bash
uv sync
uv run pr-assistant init-db
```

**Upgrading an earlier database:** back up the database file, then run `init-db`
again. Other commands refuse to run until you do. Existing rows are not changed.
There is no downgrade: older code refuses to open an upgraded database, so going
back means restoring the backup.

Commands below omit the `uv run` prefix. Add it, or activate `.venv`. The global
option `--db FILE` goes before the command. Every command has `--help`.

## Projects

```bash
pr-assistant project create \
  --name "Dinosaur activity book" \
  --category childrens_activity_book \
  --niche "Dinosaur puzzles and mazes" \
  --audience "Parents of children aged 5 to 9" \
  --country US --language en --format paperback \
  --keyword "dinosaur activity book" --keyword "dinosaur mazes"

pr-assistant project list            # add --all to include archived projects
pr-assistant project show 1
pr-assistant project archive 1       # archived projects are read-only
pr-assistant project restore 1
```

`project create --from-file project.json` accepts the same fields as JSON; see the
`project` objects in `data/samples/sample_projects.json`.

## Keyword research

```bash
pr-assistant keywords research 1           # generate suggestions
pr-assistant keywords list 1               # filters: --tier --origin --supported-only
pr-assistant keywords show 4               # one keyword with all linked data
pr-assistant keywords ideas 1              # product ideas and seasonal suggestions
pr-assistant runs list 1                   # research history
```

Every keyword shows one of two statuses, worked out each time you look:

| Status | Meaning |
|--------|---------|
| **Supported by data** | At least one imported metric **above zero** is linked, from a source that is recorded and not retracted |
| **Suggestion (unverified)** | Anything else, including your own keywords |

"Supported by data" does **not** mean demand is high. One search a month, or a
single Trends point of 1, is enough. Read the figures and their source.

Each keyword also has an **origin**: `user_entered`, `rule_generated` (always
marked as a suggestion) or `imported`. `llm_generated` is reserved and nothing
creates it. Origin records how a keyword *first* arrived and never changes. Tiers
and search intent come from word rules, so treat them as suggestions too.
Imported keywords have no tier.

Suggestions are **not evidence of market demand**. The rules are **English only**.
For other languages, only your own keywords are recorded. Seasonal suggestions
exist for `AU`, `CA`, `GB`, `IN` and `US`. The calendars were written by hand and
have **not been checked against an external source**. Their months are meant to
show when an occasion falls, not when people search or buy. Running research again
adds only what is new.

## Importing figures

Only import data you are permitted to use. An import creates its own source, so you
give the provenance on the command line. It saves **everything or nothing**: any
error lists the rows and columns concerned and writes nothing. Row numbers match
a spreadsheet (the first line is row 1).

Required for both imports: `--file`, `--title`, `--collected-on` (the day the data
was obtained, `YYYY-MM-DD`) and `--country`. Optional: `--url`, `--reference`,
`--publisher`, `--llm-permission`, `--llm-basis`, `--marketplace-content`. The file
name and SHA-256 checksum are added to the source's reference automatically.

Limits: 5 MB, and 50,000 rows or values. Files must be UTF-8 CSV.

### What each import records

The metric type (`search_volume` or `relative_interest`), the source type,
whether the data is synthetic, the file's SHA-256 checksum and two fingerprints of
the parsed data. They are saved with the research run and cannot be rewritten.
The import summary and `import list` show them. Imports saved before this was
added show "Saved before content fingerprints were recorded"; nothing is filled in
for them afterwards.

### Duplicates

Checked per project; another project may import the same data.

| Check | Catches | To import anyway |
|-------|---------|------------------|
| File checksum | The identical file, under any name | Retract the earlier source |
| Data fingerprint | A different file saying the same thing: other line endings, byte-order mark, quoting, padding, blank lines, column or row order, keyword capitals or spacing, `007` for `7` | Retract the earlier source, or add `--allow-same-content "why this is separate data"` |

`--allow-same-content` is for genuinely separate data that happens to be identical.
The reason and the matching batch numbers are recorded; nothing is merged, and both
imports count as separate evidence. It cannot override the checksum check, the
synthetic-data rules or the sample-history check (see "Sample data").

Any change to a keyword, country, period or value makes the data new, as does a
changed classification or method note (you are warned if only those differ). The
Trends `Category:` line is **not** compared. Overlapping files are **not** detected:
a file with one extra or one missing row counts as new data. Check `import list`.
For imports saved before fingerprints, `<1` cells were never stored, so only their
number can be compared.

### Search volume

```bash
pr-assistant import keywords 1 --file volumes.csv --source-type data_provider \
  --title "My keyword tool export" --collected-on 2026-11-20 --country US
```

`--source-type` is `data_provider`, `authorised_api`, `public_report` or
`web_page`. Tool exports usually need their columns renamed to this layout:

```csv
keyword,search_volume,country,period_start,period_end,classification,method_note
<keyword>,<whole number>,US,2025-01-01,2025-12-31,estimate,<how the provider estimates it>
```

| Column | Required | Rules |
|--------|----------|-------|
| `keyword` | yes | 1–100 characters |
| `search_volume` | yes | **Average searches per month.** Digits only: no commas, decimals, ranges such as `1K-10K`, or `<10`. Do not turn a range into a midpoint |
| `country` | yes | ISO code (`US`, `GB`) or `WW` |
| `period_start`, `period_end` | yes | `YYYY-MM-DD`; the period the figure describes; not after `--collected-on` |
| `classification` | no | `reported` (default) or `estimate` |
| `method_note` | for `estimate` | How the figure was derived |

Column order and capitalisation do not matter. Unknown, missing or repeated columns
are rejected, so delete extra columns first. A repeated keyword, country and period
within one file is an error.

**Never put Google Trends numbers in this file.** A search-volume import is rejected
if the title, publisher, URL, reference, file name or any method note names Google
Trends (such as "Google Trends", "google-trends" or a `trends.google.` link). The
same applies to `search_volume` evidence added by hand. This is deliberately
strict: a provider's method note that merely mentions Google Trends is also
rejected.

**This checks wording, not origin.** No program can tell where a bare number came
from. Trends figures under a description that never names Google Trends are
accepted.

### Google Trends

Download the time-series CSV yourself from the Google Trends website. Do not open
and save it in a spreadsheet. Check it first: this saves nothing, needs no
database, and its report hides search terms and values.

```bash
pr-assistant import trends-check --file time_series_Worldwide_<...>.csv --country WW

pr-assistant import trends 1 --file time_series_Worldwide_<...>.csv \
  --title "Trends: two search terms" --collected-on 2026-11-26 --country WW \
  --reference "<category and search type you chose, as shown on the website>"
```

`--country` and `--collected-on` are required. Neither is read from the file or its
name.

| Layout | Validation status |
|--------|-------------------|
| `Time` and plain term headings | **Checked by hand against one real export** (weekly, two terms). Automated tests use a synthetic file of the same structure |
| `Day`, `Week` or `Month` and `term: (Country)` headings | **Never checked against a real export** |

#### The `Time` layout (tested)

The structure, shown with the first lines of the **synthetic** test fixture. The
terms and numbers are made up:

```csv
"Time","Example keyword one","Example keyword two"
"2024-01-07",20,0
"2024-01-14",33,0
"2024-01-21",46,0
```

- Every heading after `Time` is a term. Quotes are optional.
- **Weekly only:** each row must be 7 days after the one before, with at least two
  rows. Daily, monthly or gapped `Time` files are rejected, because no such export
  has been seen. Each date is read as the first day of a 7-day week.
- **The file names no geography.** `--country` is recorded as you give it and
  cannot be checked. One safeguard: a file still named
  `time_series_Worldwide_...` is refused unless `--country WW`. A file name is
  never used to fill in the geography.
- It states no category or search type, and does not say whether a heading is a
  search term or a topic. Record what you know with `--reference`.
- A `Category:` line, or a heading that also names a country, is rejected: the two
  layouts are never mixed.
- **Nothing in this layout proves a file came from Google Trends.** Any weekly file
  of 0–100 numbers under a `Time` heading is accepted by `import trends`. You are
  stating where it came from.

This says nothing about other exports: other countries, date ranges, single terms,
website languages or later changes by Google may differ.

#### The `Day`, `Week` or `Month` layout (not validated)

Written from knowledge of the format and tested only with hand-made files:

```csv
Category: All categories

Week,<term one>: (United States),<term two>: (United States)
2025-01-05,<0-100 or "<1">,<0-100 or "<1">
```

The first column is `Day`, `Week` or `Month` (`YYYY-MM` for months). Each other
column is `term: (Country)` with an English country name or `Worldwide`, matching
`--country`. Gaps between dates are accepted.

#### What the values mean (both layouts)

- They are stored as `relative_interest` on a 0–100 index. **They are not search
  volumes.** Treat each export as having its own scale: do not compare figures from
  different exports.
- **A `0` is not zero searches.** It can mean interest too low to register against
  the export's highest point, or too little data. It is stored as 0 and does not
  support a keyword. A keyword whose points are all 0 is listed with that warning.
- `<1` is not a number, so it is not stored. The summary counts how many were
  skipped. For the same reason, no lowest or average value is shown. `<1` has not
  been seen in a real file of the `Time` layout.
- A week or other period that had not ended before `--collected-on` is imported and
  marked as possibly incomplete.

An unexpected layout is rejected, not guessed.

## Sources and evidence

```bash
pr-assistant source add 1 --type public_report --title "Report title" \
  --url "https://example.com/report" --collected-on 2026-11-20 --country US
pr-assistant source list 1

pr-assistant evidence add 1 --classification reported --excerpt "What it said"
pr-assistant evidence list 1                 # add --source-id 3 to filter
```

`source add` takes the **project** ID and `evidence add` takes the **source** ID.
Evidence options: `--metric-name`, `--metric-value` and `--metric-unit` (together),
`--method-note` (required for `estimate`), `--country`, `--period-start` and
`--period-end`. A Google Trends source accepts only `relative_interest`, unit
`index_0_100`.

Evidence added by hand does **not** link to a keyword. Only imports do that.

LLM permission is `unknown` unless you say otherwise, and unknown means blocked.
`--llm-permission allowed` needs `--llm-basis`. Marketplace content is always
blocked. No command sends anything to an LLM.

### Correcting mistakes

Nothing is edited or deleted. Retract the record, with a reason, then add it again:

```bash
pr-assistant source retract 3 --reason "Wrong country"     # and all its evidence
pr-assistant evidence retract 12 --reason "Typing error"   # one record
```

Retracted records stay visible, marked as retracted. They stop supporting
keywords. A retraction cannot be undone, but you can add or import again.

## Sample data

```bash
pr-assistant --db data/sample.db init-db
pr-assistant --db data/sample.db samples load
pr-assistant --db data/sample.db keywords research 1
pr-assistant --db data/sample.db import trends 1 \
  --file data/samples/sample_google_trends.csv \
  --title "SYNTHETIC trends sample" --collected-on 2026-01-15 --country US
pr-assistant --db data/sample.db import keywords 1 \
  --file data/samples/sample_keyword_metrics.csv --source-type data_provider \
  --title "SYNTHETIC tool sample" --collected-on 2026-01-15 --country US
pr-assistant --db data/sample.db keywords list 1
```

**All sample data is invented.** Run from the repository root. A separate database,
as above, keeps samples away from your own work. The sample files carry the
synthetic marker, so no confirmation is asked for.

`samples load` creates sample projects. In an empty database they take project IDs
1 to 3, so check `project list` for `[SAMPLE]` before importing.

### What a real project refuses, with no override

| Refused | Recognised by |
|---------|---------------|
| The shipped sample CSV files | their **figures**, so deleting the marker or re-saving does not help |
| A file starting with `# SYNTHETIC SAMPLE DATA` | the marker line |
| An identified synthetic dataset | figures that any sample project in this database recorded from a marked file, shipped sample content or `--declare-synthetic`, even after retraction |

### Importing into a sample project

A file that is marked, shipped, or already identified as synthetic needs no
confirmation. **Any other file is refused until you say what it is**, and nothing
is written before then:

| Option | Meaning | Real projects, later |
|--------|---------|----------------------|
| `--confirm-sample-history` | I accept that this becomes sample-project history. It is **not** identified as synthetic | Matching figures are refused **unless overridden** with a reason |
| `--declare-synthetic` | This data is synthetic | Matching figures are **always** refused |

Everything in a sample project carries the sample-data flag, so it cannot pass as
real research. That flag alone does not identify the data as synthetic: the
import's record says which it is.

### Overriding sample-project history

If real data was tried in a sample project, import it into a real project with a
written explanation:

```bash
pr-assistant import trends 4 --file export.csv --title "..." \
  --collected-on 2026-11-26 --country WW \
  --override-sample-history "My own export; I first tried it in a sample project"
```

The reason (up to 500 characters) must not be empty. The database keeps, for each
sample import matched, this import's ID, the earlier import's ID, the reason and
the time. These records cannot be edited or deleted, and `import list` shows them.
The option is needed again for every later import of those figures. It affects
**only** this check: not the three refusals above, the duplicate checks or any
validation. **It is your statement that the data is real; the tool cannot verify
it.** Data that is synthetic but was only confirmed as sample history can be
overridden, so use `--declare-synthetic` for invented data.

### Limits

- These checks compare a file's **whole set of figures** (metric type, keyword,
  country, dates, values). Adding, removing or changing one figure makes it
  different data.
- Two unrelated sources can report identical figures, especially in tiny files.
- Another database knows nothing about this one's sample projects.
- For data imported before version 0003 of the database: whether the file had a
  marker was not recorded, so unless it matches a shipped sample it counts as
  plain history; and its `<1` cells were not stored, so they cannot be compared.
- Real projects are not re-checked. Use `audit records`.

## Auditing stored records

Rules apply to new records only. This looks for earlier problems:

```bash
pr-assistant --db /path/to/research.db audit records
```

It examines a temporary **copy** and changes nothing. It reports search-volume
records tied to Google Trends, possible synthetic data in real projects and records
to review. **No findings does not mean the records are correct**, and no real
research database has been audited yet. Read [AUDIT.md](AUDIT.md) for the
procedure and its limits.

## Configuration

Copy `.env.example` to `.env` if you want to change defaults.

| Variable | Default | Meaning |
|----------|---------|---------|
| `PR_DATABASE_PATH` | `data/research.db` | SQLite file; relative to the current directory |
| `PR_LOG_LEVEL` | `WARNING` | `DEBUG`, `INFO`, `WARNING` or `ERROR` |
| `PR_LOG_FILE` | none | Also write a rotating log file |

Back up the database before upgrading. Use SQLite's backup command or close the
application first, because recent writes can be in the `-wal` file.

## Performance and locking

Measured on one 4-core Linux machine in everyday use. Timings varied up to about
twofold between rounds, so read them as rough.

| Rows (search volume, one new keyword each) | Import | `keywords list` |
|--------------------------------------------|--------|-----------------|
| 1,000 | 1–3 s | 1–2 s |
| 50,000 (the limit) | 26–37 s | 6–11 s |

These include starting the program. An import validates the whole file first, then
holds SQLite's **single write lock** while saving (about 20–35 s at 50,000 rows).
Meanwhile:

- reading commands keep working and see the data as it was before the import
- any other command that writes waits 5 seconds, then fails with
  `database is locked`. Nothing is half-written; run it again afterwards

Run large imports when nothing else is writing. The database is meant for one user
on a local disk, not for a network drive or many simultaneous writers.

## What has been verified

**Implemented and tested** (automated tests with hand-made or synthetic data; no
network): projects, sources, evidence and retraction; migrations and upgrades;
import validation, all-or-nothing writes and duplicate checks; synthetic-data and
metric-type rules; sample-history overrides; the record audit (on test databases
only); support derivation; project isolation.

**Checked against real data:** one Google Trends export in the `Time` layout. All
106 stored values matched the file. They were **not** compared with the Trends
website.

**Implemented but not validated with real-world data:**

- the Google Trends `Day`/`Week`/`Month` layout, and every kind of export other than
  the one tested (see `TRENDS_VALIDATION.md`)
- the search-volume format against any real tool's export
- keyword suggestions and search intent, never compared with real search data
- performance and duplicate checks on real research files

**Manually authored assumptions**, not derived from or checked against outside data:
keyword templates and modifier words; intent word lists and their precedence; the
countries given British spelling; seasonal calendars and months; the
`Day`/`Week`/`Month` Trends layout and country-name aliases; that a Trends date
starts its period (for weeks in the `Time` layout, the one real export supports
this); the source types that can report search volume; the list of marketplace
domains.

**Known limitations:**

- The tool cannot verify that a figure is true or where it came from.
- Overlapping or edited files are not recognised as duplicates or as sample data.
- A sample-history override is the user's own statement. It cannot be verified.
- No real research database has been audited.
- Keyword rules are English only; seasonal suggestions cover five countries.
- "Supported by data" says nothing about how strong demand is.
- Database rules back up the application's checks; they do not stop someone who
  edits the database or supplies false provenance directly. The database requires
  provenance only for sources marked as imported files.
- **Supported versions:** Python 3.12 or later is required by the package, but only
  **Python 3.12.4 on Linux** (SQLite 3.45.1, Pandas 3.1.1) has been tested. Newer
  Python versions, macOS and Windows are untested. SQLite 3.37 or later is needed.

**Planned, not built:** market demand research and any Claude use (Milestone 3),
competitor and customer analysis, scoring, reports and a dashboard. See
`DEVELOPMENT_PLAN.md`.

## Keeping private files out of Git

`.gitignore` works on file **names and locations**. It lowers the risk of an
accidental commit but **cannot catch every credential or private file**.

### What it excludes

| Kind | Examples |
|------|----------|
| Environment files | `.env`, `.env.local`, `prod.env`, `.envrc` (the empty template `.env.example` is tracked) |
| Keys, certificates, SSH | `*.pem`, `*.key`, `*.p12`, `id_rsa*`, `id_ed25519*`, `.ssh/` |
| Credentials and tokens | service-account and other JSON files, `token.txt`, `*.token`, `.netrc`, named secrets and credentials files |
| Databases, dumps, backups | `*.db`, `*.sqlite3`, their `-wal` files, `*.dat`, `*.bak`, `*.dump`, `*.sql` (except numbered migrations) |
| Research exports | CSV, TSV, JSON, text, XML, Parquet and pickle files, anywhere |
| Spreadsheets and reports | Excel, ODS, PDF, Word, presentations, HTML, notebooks, `*-report.md` |
| Archives and logs | `*.zip`, `*.tar.gz`, `*.log` and rotated copies such as `app.log.1` |
| Root folders | `private/`, `exports/`, `reports/`, `output/`, `outputs/`, `notes/`, `backups/` |
| Local build files | virtual environments, caches, coverage, build output |

Because JSON, text, HTML and SQL files are ignored by default, a **new project file
of those types** also needs an exception in `.gitignore` and in the test that lists
the approved ones.

### The only data files tracked

- `data/samples/sample_projects.json`, `sample_keyword_metrics.csv` and
  `sample_google_trends.csv`: **synthetic**, invented for testing
- `tests/fixtures/google_trends/synthetic_weekly_time_series.csv`: **synthetic**,
  with made-up terms and generated values in the layout of a Trends export

**No real Google Trends export is included**, in the repository or in the built
packages. This project has not reviewed Google's terms for redistributing Trends
data. The built packages contain the application and this README, not the tests or
sample data.

### Never commit

Your research databases, keyword-tool or other provider exports, any other Google
Trends export, customer feedback or survey data, generated reports, and any key,
token or password.

### What it cannot catch

A file with an unlisted name or no extension (a database saved as `research`), a
private Markdown document, a secret pasted into source, documentation or a tracked
file, anything added with `git add -f`, and files Git already tracks.

### Protecting databases and credentials

- Keep databases, exports and credential files **outside the project folder**; point
  to a database with `--db` or `PR_DATABASE_PATH`.
- Restrict access (`chmod 600 research.db` on Linux), and keep backups somewhere
  private. A database holds your research and anything typed into it.
- Never put a key or password in source, tests, documents or `.env.example`. The
  application currently needs none.
- Before committing, read `git status`, add files by name, and review
  `git diff --cached`. Avoid `git add -A` without checking.
- If a secret is ever committed, **revoke or replace it**. Removing the file later
  does not remove it from history.

## Development

```bash
uv run ruff check .
uv run ruff format --check .
uv run mypy
uv run pytest --cov --cov-fail-under=85
```

Tests need no network; the test setup blocks connections.
