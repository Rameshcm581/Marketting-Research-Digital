# Development Plan

## Working rules

1. One milestone at a time. The next starts only after the current one passes
   **all** of its exit criteria.
2. Every milestone must pass these checks:

   ```bash
   uv run ruff check .
   uv run ruff format --check .
   uv run mypy
   uv run pytest --cov --cov-fail-under=85
   ```

3. Each milestone adds its own migration, tests, sample data and documentation.
   Released migrations are never edited.
4. Tests need no network access or API key. External services are faked.

## Overview

| MS | Name | Delivers | Needs | Status |
|----|------|----------|-------|--------|
| 1 | Foundation and research projects | A, I (first part) | — | **Passed** (2026-11-26) |
| 2 | Keyword research and imports | B | 1 | **Passed** (2026-11-26) |
| 3 | Market demand research | C | 2 | In progress: steps 3.0, 3.1, 3.1 hardening and 3.1.1 reviewed and approved. Later steps not started |
| 4 | Competitor analysis | D | 2 | Not started |
| 5 | Customer research | E | 2 | Not started |
| 6 | Niche opportunity scoring | F | 3, 4, 5 | Not started |
| 7 | Report generation | G | 6 | Not started |
| 8 | Streamlit dashboard | H | 7 | Not started |
| 9 | Post-MVP automation (optional) | — | 8 | Not planned in detail |

The MVP is milestones 1–8.

## Milestone 1: Foundation and research projects

**Scope**

- Packaging, tooling, `.env.example`, `.gitignore`, README
- Settings, logging, error types
- Domain models: research project, source, evidence
- LLM permission rule (pure function; nothing calls an LLM yet)
- SQLite connection layer, migration runner, migration `0001`
- Repositories and services for projects, sources and evidence
- CLI: `init-db`, `project create|list|show|archive|restore`, `samples load`
- Synthetic sample dataset

**Not included:** keyword generation, imports, any network or LLM call, scoring,
reports, dashboard. Sources and evidence have a service API but no CLI entry
commands until MS2. Projects cannot be edited yet; archive and recreate instead.

**Exit criteria**

- [x] Every project field in `PROJECT_SPEC.md` §3A is validated, with tests for
      valid and invalid input
- [x] Projects persist and reload unchanged, including keyword order
- [x] A source without URL or reference, collection date or country is rejected
- [x] Evidence without a source is rejected by both service and database
- [x] An estimate without a method note is rejected by both model and database
- [x] LLM permission defaults to blocked; marketplace sources cannot be allowed
- [x] Synthetic sources are rejected outside sample projects
- [x] Sources and evidence cannot be updated or deleted
- [x] Migrations are idempotent, atomic and detect edited or unknown versions
- [x] Loading samples twice creates no duplicates; a failed load leaves nothing behind
- [x] CLI reports expected errors without a traceback
- [x] All four checks above pass

## Milestone 2: Keyword research and imports

- CSV import framework (Pandas) with row-level error reporting
- Keyword metric import from tools the user is licensed to use
- Google Trends CSV import, stored as relative interest
- Rule-based primary, secondary and long-tail generation; intent classification;
  related product ideas; seasonal calendar by country, labelled as suggestions
- Derived support status; CLI to add sources and evidence; retraction records

**Not included:** any LLM or network call, market-demand research, competitor
analysis, scoring, reports, dashboard.

### Implementation checklist

1. Baseline: all checks pass before changes; record the checksum of migration 0001
2. Migration `0002`: six tables, constraints, project-isolation and append-only
   triggers. Migration 0001 is not edited
3. Domain: new vocabularies, keyword, retraction and run models, support
   derivation, metric-source rules
4. Rules (`agents/keywords/`): generation, intent, product ideas, seasonal calendar
5. CSV (`providers/`): Pandas reader, keyword metric format, Google Trends format
6. Repositories and services: research runs, imports, keywords, retractions
7. CLI: `source`, `evidence`, `import`, `keywords`, `runs`
8. Synthetic sample CSV files
9. Tests for each requirement, run offline; upgrade test from a Milestone 1 database
10. Documentation, quality checks, safeguard check

### Exit criteria

- [x] Migration 0002 applies to a new database and to a Milestone 1 database
      without changing existing rows; migration 0001 is unchanged
- [x] Malformed imports report row-level errors and change nothing, including
      failures after writing has started
- [x] A duplicate file is rejected per project by checksum
- [x] Trends values are stored only as `relative_interest` and can never become
      search volume (for Trends exports and sources that identify themselves as
      Trends; see the limits in "Milestone 2 result")
- [x] A keyword shows **Supported by data** only through a linked, sourced,
      unretracted metric above zero; no status column exists
- [x] Generation is deterministic and repeatable, and labels its output as
      suggestions; nothing creates `llm_generated` keywords
- [x] Sources and evidence can be added, listed and retracted from the CLI;
      history is preserved
- [x] No record can link two projects
- [x] Sample import files cannot enter a real project
- [x] LLM deny-by-default and marketplace rules still hold; retracted content is
      blocked
- [x] All tests run offline and all four checks pass

## Milestone 3: Market demand research

- Evidence review states and demand summary with citations
- Provider adapter interface with a fake used in tests
- `llm/` gateway: policy gate, budgets, call log
- Optional web search, two-step as in `ARCHITECTURE.md` §6.3
- Optional LLM keyword suggestions (always `llm_generated`)

**Exit:** blocked content cannot reach the fake client; budget caps stop calls;
unapproved search results are excluded from summaries; all features other than
the LLM ones work with no credential.

**Decide before starting:** model, monthly budget, and whether to enable web
search at all. Verify API details and prices again.

**Carried over from MS2:** the gateway must check retraction of both sources and
evidence, and must apply source permissions to imported keyword text.

## Milestone 4: Competitor analysis

- Competitor models, manual entry and CSV import with required source
- Comparison table; price statistics per currency and format, with sample size
  and observation dates
- Differentiation gaps from recorded attributes

**Exit:** a competitor without a source is rejected; currencies are not mixed;
statistics show sample size and warn when it is small.

## Milestone 5: Customer research

- Feedback and survey import; personal-data warnings
- Local theme tagging; complaints, missing features, expectations, preferences,
  price sensitivity, differentiation opportunities
- Optional LLM theming through the MS3 gateway

**Exit:** each theme traces to feedback IDs with count and sample size; blocked
feedback is processed locally only.

## Milestone 6: Niche scoring

- Configurable weights; one documented rubric per criterion
- Assumptions register; profit estimate calculator
- Immutable score snapshots; comparison and history

**Exit:** removing any evidence never raises a total (property test); empty data
yields total 0, coverage 0 and "Insufficient evidence"; zero competitors leaves
competition opportunity unscored; each score has an explanation and evidence IDs.

## Milestone 7: Reports

- One report model; Markdown, Excel (OpenPyXL) and PDF renderers
- Citation resolution, source appendix, empty-section wording, sample watermark

**Exit:** every citation resolves; all 11 sections exist; Excel formula-injection
test passes; formats contain the same facts.

## Milestone 8: Dashboard

- Streamlit pages listed in `PROJECT_SPEC.md` §3H, calling services only

**Exit:** Streamlit `AppTest` smoke tests for each page; manual walkthrough from
new project to downloaded report; binds to localhost.

## Milestone 9: Post-MVP (optional)

Possible items: scheduled re-research, licensed provider adapters, the official
Trends API if access is granted, agentic research with approval steps. Plan these
only after the MVP has been used on real decisions.

## Main risks

| Risk | Effect | Response |
|------|--------|----------|
| Little real demand data without paid tools or API access | Many niches score "Insufficient evidence" | This is correct behaviour. Make manual entry and CSV import quick. |
| Manual entry is tedious | The tool goes unused | Prioritise CSV templates in MS2, MS4 and MS5 |
| Platform terms change | A permitted source stops being permitted | Per-source permission with a recorded basis |
| Scores read as forecasts | Poor business decisions | Show coverage, assumptions and limitations next to every score |
| Model or API changes | LLM features break | Keep all SDK use in `llm/`; keep offline features independent |

## Milestone 1 result

**Passed on 2026-11-26** with Python 3.12.4 and SQLite 3.45.1 on Linux.

| Check | Result |
|-------|--------|
| `pytest` | 193 passed |
| Coverage (lines and branches) | 99.6% (required: 85%) |
| `ruff check`, `ruff format --check` | Clean |
| `mypy --strict` (application code) | Clean, 23 files |
| Safeguard check | 7 safeguards disabled one at a time in a temporary copy; tests failed for each |
| Command-line smoke test | Initialise, create, load samples, list, show, archive, restore and invalid input behaved as expected |
| Packaging | The built wheel includes the migration; the lockfile is current |

The safeguard check was a one-off, not part of the test suite. It covered delete
triggers under `INSERT OR REPLACE`, the evidence update trigger, the synthetic
source trigger, the estimate constraint, deny-by-default LLM permission,
marketplace detection and transaction rollback.

**Found and fixed during review:** marketplace detection checked only a source's
URL. A marketplace link typed into `reference` could be marked as allowed for LLM
use. Both fields are now checked, with regression tests. Plain wording such as
"seen on a marketplace listing" still cannot be detected, so the user must tick
the marketplace flag; unrecorded permission stays blocked either way.

**Not verified:** other operating systems, and Python versions newer than 3.12.

## Milestone 2 result

**Passed on 2026-11-26** with Python 3.12.4, SQLite 3.45.1 and Pandas 3.1.1 on
Linux.

| Check | Result |
|-------|--------|
| `pytest --cov --cov-fail-under=85` | 604 passed (193 from MS1, 411 new) |
| Coverage (lines and branches) | 99.21% |
| `ruff check`, `ruff format --check` | Clean |
| `mypy --strict` (application code) | Clean, 49 files |
| Migration 0001 | Byte-identical to the MS1 release; a test now pins its checksum |
| MS1 tests | No test file changed. `conftest.py` gained 13 lines that block network access |
| Upgrade | A database written by the MS1 code upgraded; `project show` differs only by a new `Period:` line |
| Safeguard check | 29 safeguards (7 from MS1, 22 new) disabled one at a time; all caught, one only after adding tests |
| README sample walkthrough | Ran as written |
| Packaging | The wheel includes both migrations and the new packages; the lockfile is current |

The safeguard check is a one-off script, not part of the test suite. The first run
caught 28 of 29. It missed the guard rejecting numbers and datetime values as
dates, because tests tried only text. `tests/test_strict_dates.py` closed the gap
and the safeguard was then caught.

**Found and fixed during this milestone:**

- *Inherited from MS1:* `collected_on="0"` was saved as 1970-01-01, and numeric
  timestamps were accepted. New input now requires `YYYY-MM-DD`.
- The Trends summary showed a "lowest" value that ignored unstored `<1` points, so
  interest looked higher than it was. No lowest or average is shown now.
- Import errors could repeat terminal control codes from a file.
- A control character in a Trends `Category:` line, or a very large ID, caused an
  unhandled error.
- A file starting with a blank line gave a misleading error.
- Listing keywords was slow, mostly from per-character text checks inherited from
  MS1. A faster check, tested against every Unicode character, accepts exactly the
  same text.

**Other changes to earlier behaviour:** the sample project file's Trends unit is
now `index_0_100`; `project show` lists at most 10 evidence records per source;
large numbers no longer print in exponent form; the CLI is now a package.

**Measured speed** (one run each, search-volume CSV, one new keyword per row, this
machine). Timings varied noticeably between runs.

| Rows | Import | `keywords list` |
|------|--------|-----------------|
| 1,000 | 1.9 s | 0.3 s |
| 4,000 | 6.1 s | 1.7 s |
| 16,000 | 28 s | 3.7 s |
| 50,000 (limit) | 66 s | 17 s |

An import holds the database write lock while saving, so other writes can fail
after 5 seconds during a large one.

**Limits and unverified points** (as found at the end of Milestone 2; the
hardening pass below changes the synthetic-marker, duplicate and speed points):

- **The Google Trends parser has not been tested with a real export.** A web search
  did not confirm the current layout. Test files are hand-made. Other layouts are
  rejected.
- The application cannot tell where a number came from. Trends figures typed into
  a search-volume file, under a source that never mentions Trends, would be
  accepted.
- The synthetic-sample protection relies on the marker line; deleting it from a
  sample file defeats it.
- Duplicate detection compares exact bytes, so a re-saved file is treated as new.
- Keyword rules and intent are English word rules that have not been compared with
  real search data. Some phrases read awkwardly.
- Seasonal calendars were written by hand, not checked against an external source.
- Not verified: other operating systems and Python versions newer than 3.12.

## Milestone 2 hardening (before Milestone 3)

A validation pass over Milestone 2. No Milestone 3 work.

| Workstream | Outcome |
|------------|---------|
| A. Real Trends export | Pending at the time: none supplied (see the later section). Parser acceptance unchanged. Added `import trends-check` and `TRENDS_VALIDATION.md`; two error messages now name missing values and repeated dates |
| B. Provenance | Recorded per import; shipped and sample-project figures refused in real projects; search volume refused where wording names Google Trends |
| C. Duplicates | Data fingerprint added beside the file checksum; a recorded reason can override it |
| D. Documentation | Verified, unvalidated, assumed, limited and planned are listed in the README |
| E. Tests | See below |
| F. Git | Repository prepared; nothing committed without approval |

**Schema:** migration 0003, triggers only (`DATABASE_SCHEMA.md`, Part 3).
Migrations 0001 and 0002 are byte-identical to their releases.

**One existing expectation changed:** the Milestone 1 upgrade test now expects
migrations `[2, 3]` instead of `[2]`. No other existing test was edited.

**Speed.** In three alternating runs at 50,000 rows, the median import took 26.8 s
after hardening and 23.7 s with the Milestone 2 code, about 13% longer; no
difference was measurable at 1,000 rows. Fingerprints are now computed once, before
the write lock. The 66 s recorded for 50,000 rows in the Milestone 2 result did not
reproduce: the same code later took 18–33 s, so that single figure should not be
relied on.

**Decisions the owner may want to change**

- No new mandatory command-line flag declares data real or states the metric type.
  The importer and column name already fix the metric type, and a flag typed from
  habit verifies nothing. Adding one would change the Milestone 2 commands.
- A mention of Google Trends anywhere in descriptive text, method notes included,
  blocks `search_volume`.
- Figures once imported into a sample project can never enter a real project of
  that database.

**Results** (2026-11-26; Python 3.12.4, Linux)

| Check | Result |
|-------|--------|
| `pytest --cov --cov-fail-under=85` | 832 passed (604 existing, 228 new) |
| Coverage (lines and branches) | 99.15% |
| `ruff check`, `ruff format --check` | Clean |
| `mypy --strict` (application code) | Clean, 51 files |
| Upgrade from databases made by the real M1 and M2 code | No existing row changed; M2 listing output identical |
| README sample walkthrough; package build | Ran; the wheel contains all three migrations and created a new database |
| Network | A traced run of 830 tests, with an empty environment, made no IPv4 or IPv6 call |
| Safeguard check | 42 new protections disabled one at a time: 41 caught in the first run. The miss (duplicate checks against older batches must stay within one project) got a test and was then caught. Targeted re-runs also confirmed both write-lock re-checks, label-independent synthetic matching and the report's leak tests |

The safeguard check is a one-off script, not part of the test suite.

**Status at the end of that pass:** conditionally ready for Milestone 3. Open:
validation with a real Trends export (see the next section), and the first commit,
which needs the owner's approval.

## Real Google Trends export validation

The owner supplied a genuine Google Trends export. Details are in
`TRENDS_VALIDATION.md`. No Milestone 3 work, and no schema or migration change.

**Result:** the importer as it stood **rejected** the file (`Time` header, plain
term headings). A second layout was added for it. The earlier layout is unchanged
in what it accepts, and has still never been checked against a real export.

| One-off check on the genuine file | Result |
|-----------------------------------|--------|
| Rows read | 53 weekly observations, 2 terms |
| Evidence saved | 106, all `relative_interest`; no `search_volume` |
| Separate comparison with the file | 106 of 106 match; none missing or extra |
| Compared with the Trends website | **Not done** |

The export is no longer included in the project (see "Real export removed"); the
automated tests use a synthetic fixture.

**Also changed for both layouts:** a period that had not ended before the
collection date is marked as possibly incomplete (the export's last week was one);
the note on zeros is clearer; `keywords list` now says when all of a keyword's
Trends points are 0, where it used to show nothing.

**Open:** the website comparison; any other kind of export.

| Quality gate (2026-11-26; Python 3.12.4, Linux) | Result |
|-------|--------|
| `pytest --cov --cov-fail-under=85` | 913 passed (832 earlier, 81 new) |
| Coverage (lines and branches) | 99.18% |
| `ruff check`, `ruff format --check`, `mypy --strict` | Clean |
| Safeguard check | 13 new rules disabled one at a time in a temporary copy; all caught |

## Sample-data policy refinement and Git baseline

No Milestone 3 work.

**Policy.** Marked, shipped and identified synthetic data stay refused in real
projects with no override. Other sample-project history is refused by default and
can be overridden with a recorded reason. Unrecognised imports into sample projects
need confirmation or a synthetic declaration (`README.md`, "Sample data").

**Schema:** migration 0004 drops one 0003 trigger and adds an append-only audit
table with seven triggers (`DATABASE_SCHEMA.md`, Part 4). Migrations 0001, 0002
and 0003 are unchanged, and tests pin their checksums. It has been applied only to
test databases.

**Audit.** `pr-assistant audit records` replaces a temporary script (`AUDIT.md`).
**No real research database has been audited.**

**Git exclusions.** Data, credential, database, report and archive file types are
ignored by name; the tracked data files are listed one by one.

**Existing tests changed because the policy or migration list changed**

- From the Milestone 2 release: the upgrade test expects `[2, 3, 4]`; one
  sample-project import in the keyword import test now passes the confirmation.
- Added during hardening: tests of the old absolute history rule now expect the
  new one; upgrade tests expect migration 0004 and its table.

| Check (2026-11-26; Python 3.12.4, Linux) | Result |
|-------|--------|
| `pytest --cov --cov-fail-under=85` | 1042 passed (913 before this change); 99.09% coverage |
| `ruff check`, `ruff format --check`, `mypy --strict` | Clean |
| Upgrade from databases made by the real M1, M2 and earlier hardening code | No existing row missing or changed; M2 and hardening listings identical |
| README sample walkthrough; package build | Passed; the wheel includes migration 0004 and created a new database |
| Network | A traced run (1035 tests, before the last 7 were added) made no IPv4 or IPv6 call |
| Safeguard check | 121 protections disabled one at a time; see below |

**Safeguard check.** The broad run reported 116 of 121 caught. Nine of those were
rejected as evidence: seven edits to migration 0003 were caught only by its
checksum test, one edit to 0004 had broken the SQL, and one was caught only by a
text comparison. One mutation had not applied, and four were missed. Tests were
added for the four misses. Targeted runs, using behaviour tests that first passed
unchanged, then detected all 14, so each of the 121 has behavioural evidence. The
scripts are one-off and not part of the test suite.

## Real export removed before the first commit

Google's redistribution terms have not been reviewed, so nothing from the genuine
export is distributed.

- The unredacted export was removed from the project. It had never entered Git.
- Rows, terms and details copied from it into the README, a source-code comment,
  tests and documents were removed too. The README and the comment had also been
  built into the wheel.
- The real-format tests now use a synthetic fixture, generated by a formula that a
  test checks. No test depends on the genuine file.
- The source archive is now an allow-list (application, README and build
  settings), so tests and fixtures are not packaged.

| Check (2026-11-26; Python 3.12.4, Linux) | Result |
|-------|--------|
| `pytest --cov --cov-fail-under=85` | 1046 passed; 99.09% coverage |
| `ruff check`, `ruff format --check`, `mypy --strict` | Clean |
| Wheel and source archive, every member inspected | No original file or data row; no tests, fixtures or sample data |
| Traced test run | No attempt to open the genuine file; no IPv4 or IPv6 call |
| New guards (fixture, archive and ignore rules) | Five breakages, all caught |

Earlier sections of this plan record results as they were at the time. Figures such
as test counts, and the earlier inclusion of a real export, are superseded here.

## Milestone 3, step 3.0: marketplace protection

**Status: reviewed and approved.** Plan:
`docs/milestones/MS3_IMPLEMENTATION_PLAN.md`. This step added no LLM gateway, AI
library, API call or migration.

**Closed:** sources linking to Payhip or Gumroad could be marked allowed;
marketplace links in a title or publisher were not seen; marketplace names in
words were not seen; there was no check of evidence text. All rules are now in
`domain/marketplace.py`, apply to new sources and again at every permission check,
and outrank any permission.

**Enforced from step 3.1:** the gateway calls `evidence_llm_block_reason` for
every record.

## Milestone 3, step 3.1: shared LLM foundation and permission enforcement

**Status: reviewed and approved.** Called step 4 in the implementation plan. Report:
`docs/milestones/MS3_STEP_3_1_COMPLETION_REPORT.md`.

Built: provider contract, gateway, registry, settings, permission enforcement,
evidence grants (migration 0005), preview and cost estimate, budget and execution
log interfaces, offline fake. **Not built in this step:** real adapters, SDKs,
durable budget ledger, commands, research outputs.

## Milestone 3, step 3.1 hardening

**Status: reviewed and approved.** Report:
`docs/milestones/MS3_STEP_3_1_HARDENING_REPORT.md`.

Matching made linear and bounded; deep percent-encoding closed; revocation of a
source's LLM permission (migration 0006); single use of approvals tied to the
database record; real providers unavailable unconditionally; upgrade, backup and
restore verified. Retention and deletion of stored request text were only designed
in this step; step 3.1.1 implemented them.

## Milestone 3, step 3.1.1: security closeout

**Status: reviewed and approved.** Report:
`docs/milestones/MS3_STEP_3_1_1_SECURITY_CLOSEOUT_REPORT.md`.

Closed the run-on address gap (`etsy.com.Then`); 90-day retention of request text
with deletion on command (migration 0007); request lifecycle with permission checks
at the point of transmission; named ignore exceptions for approved reports. About
1.4 s for 21,200 measurements was accepted.
