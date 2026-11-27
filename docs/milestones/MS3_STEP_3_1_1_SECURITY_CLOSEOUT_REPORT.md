# MS3 Step 3.1.1: Security Closeout

Branch `security/ms3-step-3-0-marketplace-protection`, on top of `a8e7d51`. Nothing is
staged, committed or pushed. No real provider, adapter, API call, web search, retry or
fallback was added, and no dependency changed.

**Reviewed and approved.** One change followed the review, during Git finalization:
report ignore rules now ignore letter case (section 11). Sections 1 to 9 record the
results as reviewed.

## 1. Summary

| Requested | Result |
|-----------|--------|
| Close the `etsy.com.Then` gap | Closed. 17 of 56 probe variants were missed before, none after |
| 90-day request-content retention | Implemented. Deletion happens only on command |
| Migration | `0007` added. `0001`–`0006` unchanged |
| Revocation and execution boundary | Explicit lifecycle. Permissions are re-checked in the transaction that starts transmission, in code and in the database |
| Git hygiene | Reports are approved one at a time. The Linux limit found here was fixed after review, see section 11 |
| Performance | No limit changed. Same measured range or slightly faster |
| Quality gates | All four pass: 2,409 tests, 99.37% coverage |
| Safeguard checks | 351 of 351 caught, after fixing 6 test gaps found by the first runs |

## 2. Files changed in this step

**New**

| File | Contents |
|------|----------|
| `db/migrations/0007_llm_retention_and_lifecycle.sql` | Tables, data move, triggers |
| `domain/llm_requests.py` | Retention period, lifecycle sets, selection and result types |
| `db/repositories/llm_requests.py` | SQL for content, retention, states and deletions |
| `services/llm_requests.py` | List, cancel, close, dry run, delete, cleanup |
| `cli/llm_requests.py` | `pr-assistant llm-requests` |
| `tests/test_llm_lifecycle.py`, `tests/test_llm_retention.py`, `tests/test_marketplace_punctuation.py` | New tests |

**Changed**

| File | Change |
|------|--------|
| `domain/marketplace.py` | Run-on addresses, HTML references |
| `llm/gateway.py` | Lifecycle and staged sending |
| `llm/execution_log.py` | Content, retention and end state |
| `db/database.py` | `secure_delete` on every connection, `compact()` |
| `domain/llm.py` | `RequestState` |
| `db/repositories/llm.py` | One method moved out |
| `services/llm_permissions.py` | Corrected a docstring |
| `cli/__init__.py` | Registers the new command |
| `.gitignore` | Three report exceptions |
| Tests: `test_llm_gateway`, `test_llm_permissions`, `test_llm_hardening`, `test_llm_upgrade`, `test_database_guards_m2`, `test_m2_compatibility`, `test_repository_hygiene` | New cases; helpers and migration lists updated for `0007` |
| Documents: `README`, `PROJECT_SPEC`, `ARCHITECTURE`, `DATABASE_SCHEMA`, `DEVELOPMENT_PLAN`, MS3 implementation plan, hardening report (notice that it is partly superseded) | |

Paths without a folder prefix are under `src/publishing_research/`. In the MS3 plan,
later research migrations are now numbered `0008` onwards.

## 3. Marketplace detection

An address followed at once by punctuation and more text is now matched, including
percent-encoded and HTML-reference forms (`%2E`, `&#46;`, `&period;`), in any letter
case, with subdomains, for every listed marketplace.

- **Probe:** 56 variants. Before: 17 missed. After: 0. Unrelated look-alikes in the
  probe are still not matched.
- **Nothing weakened:** a randomised test checks that every text the earlier rule
  matched is still matched. URL normalisation, the five decoding rounds and the size
  limits are unchanged.
- **Decoding cannot hide a link:** text containing HTML references is searched both as
  written and decoded. A reference that cannot be read counts as found.
- **Gateway:** a test confirms that such text never reaches a provider, and that an
  unrelated address can still be allowed and sent.

**What counts as a different site.** A longer dotted name is *not* matched if at least
two more labels follow and it ends in `.com`, `.org`, `.net`, `.edu`, `.gov`, `.info`,
`.biz`, `.example`, `.test` or `.invalid`, or if it is a country address under `.co`.
This brings two deliberate changes in behaviour:

- `etsy.com.au` and a file name such as `etsy.com.csv` are now matched.
- `gum.co.in` written in lower case is treated as an unrelated Indian address, while
  `gum.co.In` is treated as a sentence running on and is matched.

## 4. Retention

| Item | Behaviour |
|------|-----------|
| Period | 90 days, fixed in code and enforced by a database check. It is **not configurable**; the earlier design proposal had configurable settings |
| Dates | Creation and expiry are stored for every request |
| Automatic deletion | None. Expiry only makes text eligible |
| Selection | Exactly one of `--expired`, `--request`, `--project`, `--source` |
| Reason | Required for any deletion before expiry |
| Dry run | `--dry-run` changes nothing. The real run works out the selection again inside its write transaction |
| Eligible | Finished requests only (`transmitted`, `failed`, `cancelled`). Others are reported as skipped |
| Audit | Cause, reason, selection, time and cleanup status; append-only |
| Kept | IDs, task, provider, model, prompt version, price, estimate, state history, outcome, tokens, cost, fingerprints |
| Never deleted | Sources, evidence, keywords and project records |

**Interrupted deletion.** The deletion record and the removal of the text are one
transaction. Cleaning the files (`VACUUM`, then a truncating WAL checkpoint) comes
after and is recorded only if it succeeds. If it cannot, the command exits with an
error, `list` shows `file cleanup pending`, and `llm-requests cleanup` finishes it.
Tests force-kill the process at three points and then complete the deletion. A test
also shows that cleaning removes text left behind by an earlier unprotected deletion.

**WAL, journals and backups** (also in the README):

- Until cleanup succeeds, deleted text may remain in the database or WAL file.
- Deletion does not reach backups, other copies, a stray `-journal` file left by
  another tool, filesystem snapshots, flash-drive or swap remnants, or anything a
  provider has received.
- **Restoring an older backup brings deleted text back and removes the record of its
  deletion.** Delete again after any restore.

## 5. Migration 0007

It adds six tables (request content, retention dates, deletion batches, content
deletions, cleanups, state events) and their triggers, then moves existing data:

1. Copies each request's text and sets expiry to 90 days after it was requested.
2. Builds each request's state history from its outcome. A request with no outcome
   stays `transmitting`: whether it was sent is unknown, and it is never reported as
   unsent.
3. **Checks that every text was copied exactly, and aborts everything if not.**
4. Only then drops the old `content` column.

It runs only through `init-db`. A test runs other commands against version 4 and
version 6 databases and confirms that none upgrades them. Requests already past expiry
are **not** deleted by the upgrade.

Triggers enforce, independently of the Python code: content is written only at
approval and never put back; states follow the lifecycle; an outcome exists only for a
transmitting request and matches its end state; transmission starts only if the project
is active and every linked record is still permitted; text is deleted only for a
finished request with a deletion record; retention deletion needs real expiry; and
history and audit tables are append-only.

**A bug found by the tests during this step:** the first version of the lifecycle
trigger rejected the first `approved` event, so every send failed (138 test failures).
It was fixed before any of the results below.

## 6. Revocation and execution boundary

| State | Meaning |
|-------|---------|
| previewed | Nothing stored |
| approved | Recorded. The approval is used up |
| queued | Budget set aside |
| transmitting | **Point of no return** |
| transmitted | Completed |
| failed | **May or may not have reached the provider** |
| cancelled | Nothing was sent |

`execute` performs approval through `transmitting` in one write transaction. Staged
sending (`approve`, `queue`, `transmit`) checks every rule again in `transmit`, in the
same write transaction that marks the request `transmitting`, so a revocation cannot
fall between the check and that mark. A refused request is cancelled and its budget
released. Tests change permissions between preview, approval, queueing and
transmission.

With the application's re-check removed, all 10 of those cases still failed to send,
because the `0007` trigger refused the transmission.

**A request that has started transmitting cannot be recalled**, by this application or
from a provider that has received it. A request left `transmitting` by a crash can be
closed after one hour, and is then recorded as failed and **possibly sent**.

## 7. Upgrade, backup and recovery tests

| Check | Result |
|-------|--------|
| Database created by the committed code `a8e7d51`, then upgraded | Refused until upgraded explicitly; `0005`–`0007` applied; 32 rows in the earlier tables compared, none changed; new tables empty; integrity and foreign keys OK |
| Its pre-upgrade backup | Opens with the committed code, rows identical |
| Database created by the Step 3.1 hardening code with real requests, then upgraded | Request text and all other request columns identical; states correct; deleting removed the old question text from all database files while the evidence excerpt remained |
| Forced kills during `0005`–`0007` | After each of 69 statements and before each commit: 72 kills, 0 problems |
| Automated tests | Every earlier version upgrades; a failing script leaves nothing behind; busy and simultaneous upgrades; abort on an incomplete or altered copy or an unusable date; kills around the column drop; `0006` backup restored with the README commands; why the WAL must be moved on restore; a pre-deletion backup brings text back |

All of this used temporary databases with invented data. No existing research database
was opened or changed.

## 8. Performance

Measured on this 4-core Linux machine with SQLite 3.45.1.

| Case | Result |
|------|--------|
| 21,200 measurements, `execute`, 3 alternating runs | 1.38–1.60 s (before this step: 1.46–1.77 s) |
| Same, `preview` | 1.28–1.38 s |
| 40 evidence records | Under 0.1 s |
| One record at field limits, empty cache | Ordinary text 1–3 ms; worst 32 ms (expanding characters), 14 ms (combining marks) |
| Hardening tests with the machine busy (load about 7) | 112 passed, speed limits included |

As agreed, about 1.4 s is accepted. **Tested limits, unchanged:** 10,000 characters per
checked text, 20,000 after Unicode normalisation, five decoding rounds and 25,000
keyword measurements per request. Anything over a limit is blocked. These figures are
not guarantees for other machines.

## 9. Quality gates

Final run on the finished code:

| Command | Result |
|---------|--------|
| `uv run ruff check .` | Pass |
| `uv run ruff format --check .` | Pass, 128 files |
| `uv run mypy` | Pass, 77 source files |
| `uv run pytest --cov --cov-fail-under=85` | 2,409 passed, none skipped, 99.37% coverage, about 5 minutes |

The previous step ended with 1,726 tests and 99.34%. The 85% requirement is unchanged.
No security test was removed or loosened. Existing tests and helpers were updated
where request content moved to its own table and the lifecycle added states.

**Safeguard checks.** Each check switches off one protection in a temporary copy of the
project and requires a test to fail.

| Group | Checks |
|-------|--------|
| Earlier steps (3.0, 3.1, hardening and speed), pointed at the redesigned code where needed | 248 |
| This step: detection 11, lifecycle and deletion 38, database rules 54 | 103 |
| **Total** | **351** |

The first runs missed 6. Each was a gap in the tests; none needed a change to
application code. Each now has a test, and its check was run again and caught.

| Missed | Added |
|--------|-------|
| Releasing the budget when `execute` fails after setting it aside. **This step caused the gap:** the new order writes the log before reserving, so the old test passed without reaching the release | Failures while recording `queued` and `transmitting` |
| A staged request's fingerprint matching the caller's handle. Without this check, one request's text could be sent and another recorded | A handle that borrows another request's number |
| `--source` deletion through an import with no measurements | That case |
| Recording the request text before sending. The test's faulty log also left out the dates, which hid this check | Missing text and missing dates, separately |
| Reporting the whole marketplace address (the message only; blocking was unaffected) | `amazon.com.au` and similar |
| A second database rule against putting deleted text back | That rule on its own |

One further check had failed only because of how it disabled the protection. It was
rewritten so that sending reuses the approval-time result, and re-run. One check was
added for recording the retention dates. The other catches in this step's three groups
come from runs made before the new tests were added; after those runs, application code
changed only in comment wording. To save time, later runs tried the most relevant tests
first and ran the group's full set whenever none failed.

**Other checks.**

- **Network:** tracing an end-to-end run, and the 1,356 language-model and marketplace
  tests then present, showed no internet socket activity. A deliberate local
  connection did appear in the trace.
- **Package:** the wheel and source archive contain migrations `0001`–`0007` and no
  database, `.env` or Trends export file.
- **Secrets:** a pattern search of changed and new files found only the two fake test
  keys.
- **Repository:** `0001`–`0006` match their saved hashes, `pyproject.toml`, `uv.lock` and
  `.env.example` are unchanged against the last commit, and nothing is staged.

## 10. Remaining risks and limits

- **Other ignore rules still depend on letter case on Linux (existed before this
  step).** Rules for databases, keys, `.env` files, logs and most private folders are
  in small letters, so names such as `RESEARCH.DB` or `.ENV` are not hidden there.
  Check `git status` and add files by name.
- **Report rules go by name.** `report.md`, `reports.md` or `WeeklyReport.md` outside
  the root `reports/` folder are not hidden, as before.
- **Later reports need their own ignore exception.**
- **No recall** once a request is transmitting.
- **Staged approvals cannot be resumed after a restart.** The request description is
  not stored, so an unsent one can only be cancelled.
- **`--source` deletion is broad.** It includes any request with a keyword that the
  source has measured, even if measured after the request. Use the dry run first.
- **Deletion has the reach limits in section 4**, and cannot be undone.
- **Fingerprints are not secrets-proof.** Someone with the database, which still holds
  the evidence, could test guesses of a short question.
- **The same words may remain** in sources, evidence or project records.
- **90 days is a project choice, not legal advice.**
- **Marketplace detection is not complete:** copied text with no link or name,
  unlisted marketplaces, spaced-out or look-alike letters and a name appearing only in
  a URL path are not caught. Name checks do not percent-decode. Recorded permission
  remains the main protection. The evidence-text check is still not used by any
  command.
- **The gateway is not a sandbox.** Code with direct access to Python or to the
  database file can bypass these checks.
- **Real providers remain unavailable** until a durable budget ledger exists.
- **Out of scope, still open:** a slow pattern for Google Trends column headers
  (`_TERM_COLUMN`).

## 11. After review: report ignore rules

The `*-report.md` and `*_report.md` rules were lower case, as was the root `reports/`
folder rule. On Linux they did not hide names such as `My_Report.md`. All three now
match any mix of capital and small letters. The exceptions are unchanged: each names
one file exactly.

| Check | Result |
|-------|--------|
| Old and new rules compared on 1,866 file names, case-sensitive | Nothing exposed; 249 more names hidden, all of them report files |
| The same, ignoring case | No difference |
| The five milestone documents, both ways | All can be tracked |
| A differently lettered copy of an approved name, case-sensitive | Stays hidden |
| Names that only contain "report", such as `REPORTING.md` or source files | Not hidden |

Eight test cases were added to `tests/test_repository_hygiene.py`; the README now
describes which rules depend on letter case.
