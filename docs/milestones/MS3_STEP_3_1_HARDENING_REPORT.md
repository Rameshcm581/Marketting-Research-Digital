# Milestone 3, Step 3.1: Hardening Report

**Awaiting review.**

> **Partly superseded** by
> [the security closeout report](MS3_STEP_3_1_1_SECURITY_CLOSEOUT_REPORT.md).
> Retention is now implemented (migration 0007), the `etsy.com.Then` gap is closed,
> the report ignore rules are fixed, and permissions are checked again when a
> request starts transmitting.

| | |
|---|---|
| Date | 2026-11-27 |
| Branch | `security/ms3-step-3-0-marketplace-protection` |
| Base | commit `a8e7d51` |
| Committed or pushed | **Nothing** |
| Real API calls, web requests | **None** |
| Real adapters, new dependencies | **None** |
| Migrations | 0001–0004 unchanged; 0005 unchanged in this pass; **0006 added** |

## Summary

| Area | Result |
|------|--------|
| 1. Matching speed | Fixed. Record-level checks take milliseconds. One very large keyword request still takes about 1.4 s |
| 2. Retention | **Designed and prototyped only. Nothing implemented, nothing deleted** |
| 3. Revocation | Evidence revocation worked. **Source permission revocation did not exist**; added |
| 4. Fake provider policy | Real providers are now unavailable unconditionally |
| 5. Upgrade | Atomic in every case tested. **The earlier backup advice could lose data**; corrected |
| 6. Quality gates | All pass: 1,726 tests, 99.34% coverage |

### Problems found, including in my earlier work

| # | Problem | Since | State |
|---|---------|-------|-------|
| P1 | Matching took quadratic time | Milestone 1; step 3.0 added a second case | Fixed |
| P2 | A keyword request with 2,000 measurements took **104 s to preview and 156 s to send** with a long source address. My step 3.1 testing never tried this | 3.1 | Fixed: 0.3 s |
| P3 | **A marketplace link percent-encoded six or more times was not detected** | 3.0 | Fixed: blocked |
| P4 | **Revoking all of a source's evidence grants did not stop its keywords being sent** (reproduced). The only complete stop was retraction. The 3.1 report did not say this | 3.1 | Fixed: source revocation |
| P5 | A budget object could unlock real providers by declaring itself durable | 3.1 | Fixed |
| P6 | A replacement execution log could let an approval be reused with the fake | 3.1 | Fixed |
| P7 | A real fake object with a replaced `send` method passed the offline check | 3.1 | Fixed |
| P8 | The README said to back up "the database file". That can lose committed data, and it gave no restore warning | Milestone 2 onward | Fixed |

## 1. Matching performance

### Exact cause

Reproduced: previewing 40 records of 4,000 characters took 20 s, of which 19.6 s
was in one call, `findall` on the domain pattern.

| Cause | Detail |
|-------|--------|
| Domain pattern `(?:[a-z0-9-]+\.)+[a-z]{2,}` (main) | In a long run of address characters, **even one plain long word**, it restarts at every position and re-reads the rest |
| Defanged-dot pattern beginning `\s*` | The same on long runs of spaces |
| Repeated scans (P2) | Source fields were matched again for every record and measurement using them |
| Unicode | Some characters expand 18 times when normalised. Python also re-orders stacked accents in mildly quadratic time |

**Catastrophic backtracking?** Not exponential. Each doubling of length took about
four times as long: quadratic.

**URL decoding and normalisation.** Percent-decoding is linear and limited to five
rounds; the limit was itself the bypass P3. Normalisation is handled below.

### Changes

- Both patterns are replaced by single-pass code.
- The two matching functions remember up to 2,048 answers each. They depend only on
  the text and fixed rules. Over-long text is refused before reaching that memory.
- Keyword measurements are grouped once per request; name prefixes are tested in
  one operation.
- Text that normalising lengthens too far is refused **before** any work on each
  character. My first version of this limit checked afterwards and still failed
  the load test.

### Input limits

| Limit | Value | Over it |
|-------|-------|---------|
| Text to match | 10,000 characters (longest field: 4,000) | Not read; **counts as marketplace content** |
| After Unicode normalisation | 20,000 | Same |
| Percent-decoding | 5 rounds | Same |
| Keyword measurements in one request | 25,000 (200 keywords from one two-year Trends export need about 21,200) | Request refused before checking any |
| Existing record, question and token limits | Unchanged | |

### Detection rules preserved

- The new code gave **identical results** to the old patterns on every string up to
  length 8 over a 6-symbol alphabet (6,725,601, domains), every string up to length
  7 over 8 pieces (2,396,745, defanged dots) and 1.2 million random strings.
  Regex `\s` and the whitespace used in the new code agree on every Unicode
  character. That one-off run used a candidate with the same algorithm; a smaller
  version in the test suite checks the actual project code.
- All 220 step 3.0 marketplace tests pass unchanged.
- **Three rules are stricter** (the first three limits above). They can only block
  more. None is weaker.

### Before and after

Same script, same machine, empty cache. "Before" is the complete step 3.1 code.
Other programs were running, so treat figures as approximate.

| Case | Before | After |
|------|--------|-------|
| One link check, 4,000-character dotted text | 226 ms | 1.8 ms |
| One link check, 4,000-character word | 145 ms | 0.7 ms |
| One link check, 4,000 spaces | 133 ms | 0.7 ms |
| 40 records of ordinary prose, preview / execute | 0.28 / 0.29 s | 0.05 / 0.08 s |
| 40 records of dotted text | 20.55 / 20.06 s | 0.05 / 0.08 s |
| 200 keywords × 10 measurements, 1,900-character address | **103.52 / 156.23 s** | 0.30 / 0.27 s |
| 200 keywords × 106 measurements (21,200) | Not measured | 1.4 / 1.4 s |

A source or evidence record with **every field at its limit**, with an empty cache:
ordinary text 1–3 ms; the slowest crafted input about 31 ms.

**Against the target:** met for every record-level input. **Not met for the
21,200-measurement request**: about 1.4 s, during which `execute` holds the write
lock. In an earlier profile of this case, much of the time went on loading and
validating records rather than matching. Other writers wait up to 5 s, so a much
slower machine could still see "database is locked".

### Performance regression tests

Fifteen text shapes at the 10,000 limit must finish within 0.25 s; eight times the
text must take under 24 times as long; plus heavy Unicode, record limits, a
40-record request, and counted (not timed) proof that shared fields are matched
once. Restoring either old pattern fails them.

Under four extra busy processes on four cores, with coverage tracing, the timing
tests passed in 8 of 8 runs. Two earlier rounds each failed one test and led to the
fixes above. A far slower machine could still fail them without any code fault.

**Found, outside this scope, not changed:** the Google Trends column-header pattern
(`providers/google_trends.py`, `_TERM_COLUMN`) took about 1.1 s on a crafted
16,000-character header, and slows quadratically. It only reads files you import.

## 2. Retention of exact request text: design for approval

**Nothing here is implemented. No record was changed or deleted.**

### 2.1 Today

The exact approved text is in `llm_requests.content`. The table is append-only, so
the application cannot delete it. It holds the system instructions and the user
message: project description, **your question** (stored nowhere else), evidence
excerpts, source titles and keyword texts.

**Deleting it would not delete the underlying records.** Excerpts, titles, keywords
and project fields are in other append-only tables.

### 2.2 Verified storage facts

Experiments on throwaway files, SQLite 3.45.1:

| Question | Observed |
|----------|----------|
| After `DELETE`, is the text still in the files? | **Yes**, in the database file |
| With `secure_delete=ON`, then `wal_checkpoint(TRUNCATE)` | Gone from the database and `-wal` |
| With `secure_delete=OFF` | Needed a `VACUUM` too |
| Default `secure_delete` here | On. It depends on how SQLite was built, so set it explicitly |
| Checkpoint while another connection reads | Reports busy; the `-wal` is **not** truncated |

These show only what is in SQLite's files, not what the disk still holds.

### 2.3 Configurable retention

```toml
[llm.retention]
store_content = true     # false: keep only fingerprints
content_days  = 90       # or "keep"
```

| Option | Trade-off |
|--------|-----------|
| Do not store | Least exposure; you can never show what was sent |
| Delete after N days | Audit for a limited time (suggested start: 90; **your choice**, no legal basis is claimed) |
| Keep | Full audit; exposure grows |

**Nothing is deleted automatically or silently.** A period only marks content as
due. `llm retention preview` would list exactly what is due; `llm retention apply`
would delete that previewed set after your approval, the same pattern as sending.
Changing a setting deletes nothing. A missing setting means `keep`.

### 2.4 Explicit deletion

- Select by request, by source or evidence (every request that included it), by
  project, or by age.
- Preview, then confirm with a written reason. One append-only deletion record per
  request: cause, reason, retention period if used, time.
- Only requests with an outcome, because others may be in progress. A crashed
  request never gets one, so a second command is needed to **record** a stale
  request as interrupted (possibly sent) before it can be deleted. It must not be
  possible to delete around this rule.

### 2.5 What is kept

| Removed | Kept |
|---------|------|
| System instructions and user message: question, project context, evidence blocks, keyword texts | IDs of project, request, evidence, grants and keywords; task; provider, kind, model; prompt ID, version and hash; price entry; estimate and output limit; times; status, error kind, stop reason; reported model and provider request ID; token counts, computed cost, latency; plan ID; content, evidence-text and response hashes |

**The kept data is not automatically harmless:**

- Someone with the database, which still holds the evidence and project text, could
  test guesses of a short question against the content hash.
- Record IDs show which material was used. A provider request ID links to the
  provider's records.
- Grant and revocation reasons are free text and are not covered by this deletion.

**Keep the content hash.** Approval numbering counts earlier requests by it.
Without it, a repeat would produce an old plan ID, which the database refuses: safe
but permanently blocking. Removing it needs a separate counter first.

### 2.6 What deletion cannot remove

- The evidence, sources, keywords and project text (**confirmed in the prototype:
  the excerpt remained in the files**). If material must be erased entirely, for
  example when a licence ends, **this design is not enough**; that needs a separate
  design.
- Backups, and any other copy.
- Remnants in filesystem snapshots, flash storage, swap, or temporary copies
  (`audit records` copies the database to a temporary folder and then deletes it).
- Anything already received by a provider, once real providers exist.

### 2.7 Deletion procedure, WAL and backups

1. On the deleting connection, set `PRAGMA secure_delete=ON`.
2. In one transaction, write the deletion record, then delete the content.
3. Run `wal_checkpoint(TRUNCATE)` and **check the result**. If busy, report that
   text may remain in the `-wal` and require a rerun with other commands closed.
4. Offer `VACUUM` for older remnants. It needs free space and writes a temporary
   copy that itself contains the data.
5. Report what was verified and what cannot be.

**Backups** need their own schedule: delete or rotate any older than the retention
period. Restoring an older backup brings deleted content **and removes the later
deletion records**, so run retention again after every restore. If you need proof
of deletions, export the records outside the database. Do not let file-sync tools
copy a database that is in use.

### 2.8 Proposed migration

It was run on a throwaway database holding one real request record.

```sql
CREATE TABLE llm_request_content (
    request_id INTEGER PRIMARY KEY REFERENCES llm_requests (id) ON DELETE RESTRICT,
    content    TEXT NOT NULL CHECK (json_valid(content))
) STRICT;

CREATE TABLE llm_content_deletions (
    request_id     INTEGER PRIMARY KEY REFERENCES llm_requests (id) ON DELETE RESTRICT,
    cause          TEXT NOT NULL CHECK (cause IN ('explicit', 'retention')),
    reason         TEXT NOT NULL CHECK (length(trim(reason)) BETWEEN 1 AND 1000),
    retention_days INTEGER CHECK (retention_days >= 0),
    deleted_at     TEXT NOT NULL,
    CHECK ((cause = 'retention') = (retention_days IS NOT NULL))
) STRICT;

INSERT INTO llm_request_content (request_id, content)
SELECT id, content FROM llm_requests;

ALTER TABLE llm_requests DROP COLUMN content;

CREATE TRIGGER llm_request_content_no_update
BEFORE UPDATE ON llm_request_content
BEGIN SELECT RAISE(ABORT, 'stored request content cannot be edited'); END;

CREATE TRIGGER llm_request_content_delete_needs_record
BEFORE DELETE ON llm_request_content
WHEN NOT EXISTS (SELECT 1 FROM llm_content_deletions WHERE request_id = OLD.request_id)
BEGIN SELECT RAISE(ABORT, 'record the deletion before deleting content'); END;

CREATE TRIGGER llm_content_deletions_only_after_an_outcome
BEFORE INSERT ON llm_content_deletions
WHEN NOT EXISTS (SELECT 1 FROM llm_request_outcomes WHERE request_id = NEW.request_id)
BEGIN SELECT RAISE(ABORT, 'a request without an outcome may still be in progress'); END;

CREATE TRIGGER llm_request_content_not_restored
BEFORE INSERT ON llm_request_content
WHEN EXISTS (SELECT 1 FROM llm_content_deletions WHERE request_id = NEW.request_id)
BEGIN SELECT RAISE(ABORT, 'deleted content cannot be put back'); END;

CREATE TRIGGER llm_content_deletions_no_update
BEFORE UPDATE ON llm_content_deletions
BEGIN SELECT RAISE(ABORT, 'deletion records are append-only'); END;

CREATE TRIGGER llm_content_deletions_no_delete
BEFORE DELETE ON llm_content_deletions
BEGIN SELECT RAISE(ABORT, 'deletion records are append-only'); END;
```

| Prototype check | Result |
|-----------------|--------|
| Applies; stored content identical after the move | Yes |
| Delete without a record; edit; restore after deletion | All refused |
| After a recorded deletion and checkpoint, the question is absent from the files | Yes |
| The evidence excerpt is absent | **No** (see 2.6) |
| Checked metadata kept; old approval still used; next attempt numbered 2 | Yes |

Not prototyped: the retention settings, commands, the stale-request command, and a
content table written by the gateway (it must stay in the same transaction).

**Two ways to introduce it. Please choose.**

| | A: change the schema before the first commit | B: new migration 0007 (as above) |
|-|---|---|
| Result | Content starts in its own table | Content is copied, then the column dropped, in one transaction |
| Databases already upgraded with this branch's 0005 or 0006 | **Refused** as not matching; must be restored from backup | Upgraded normally |
| Risk | Only safe if no database you keep has been upgraded | Dropping a column is structurally destructive. Back up first. Before release, add a statement that aborts unless every row was copied |

**Recommendation:** A only if you confirm that no database you keep has been
upgraded on this branch. If unsure, B.

### 2.9 Encryption at rest

| Option | Protects | Cost and limits |
|--------|----------|-----------------|
| Full-disk encryption (LUKS, FileVault, BitLocker) | A lost or powered-off machine | No code. Nothing against programs running as you, or unencrypted copies |
| Encrypted folder or volume | Files while locked | No code. Database, `-wal`, backups and SQLite temporary files must all be inside |
| Whole-database encryption (for example SQLCipher) | Database files and copies of them | New dependency and database driver; migrator, audit and tools must handle keys. **A lost key loses all research** |
| Encrypt only stored content | That column, including in backups, if the key is elsewhere | Needs a new library (Python's standard library has no authenticated cipher). Other tables stay readable. Per-request keys allow "delete the key" erasure, effective for backups only if keys are not backed up with them |
| Do not store content | No copy in the request log | Loses that audit; evidence is still stored |

**Recommendation:** now, use full-disk encryption and encrypted backups, and build
retention and deletion. Do not add an encryption library yet. This is not legal
advice.

## 3. Permission revocation

| To verify | Finding | Tests |
|-----------|---------|-------|
| Source permission revocation blocks future execution | **There was no such revocation** (sources cannot be edited). Added | Evidence, new grants, imported and measured keywords, after a successful send |
| Evidence permission revocation blocks it | Already worked | Added: blocked after an earlier successful send |
| An earlier approval cannot bypass a new revocation | Holds: all rules run again inside `execute` | Source and evidence, evidence and keyword requests; nothing recorded or reserved |
| Approval checked against exact content | Holds | Added: a change of the same length, which leaves every other part of the plan identical; what is sent hashes to what was approved; another provider refused |
| Approval cannot be reused | Held with the normal log; **strengthened** (P6) | After success, failure, restart and in parallel; a log that records nothing or the wrong row sends nothing |

**Source revocation** (`EvidencePermissionService.revoke_source`): append-only, once
per source, with a reason. It covers evidence and keywords (including the importing
source), works whatever the source's standing, and **retracts nothing**: support
status and other research are unchanged. It cannot be undone. To permit the
material again you must retract and re-add the source, and under the strict keyword
rule the old keywords stay blocked. `source list` and `project show` display it.

**Timing guarantee and its limit.** The permission check and the request record
share one write transaction, so a revocation cannot land between them. A revocation
committed before that transaction starts always applies. One arriving during it
waits (or fails as "locked" after 5 s; retry it). **A request already recorded is
still sent**, even if the revocation commits before or during the provider call
(tested). Revocation never recalls anything.

### Migration 0006, and why it was necessary

Sources are append-only, so withdrawing a permission needs somewhere new to record
it. It adds `llm_source_revocations` and five triggers (append-only; no new grant,
evidence record or keyword link in a request for a revoked source). It changes no
existing object or row. It is a new file so that a database already upgraded with
0005 is not refused. The research tables planned as 0006 will take a later number.

## 4. Fake provider policy

| Policy | Enforcement |
|--------|-------------|
| Fake allowed in tests and development | Off unless the settings enable both the system and the provider; no command reaches it; every answer says `FAKE RESPONSE` and now carries `provider_kind: offline` |
| Fake available for sample projects | Yes (tested, including keyword requests) |
| Real providers blocked for sample projects and synthetic records | Content rules at preview, and database triggers |
| Real providers unavailable until the durable ledger exists | **Two unconditional refusals:** `execute`, and the registry, which builds no real adapter and reads no key for one. The budget's self-declared "durable" flag is removed |

**Limits:** the application has no "development" or "production" mode, so
"development" means *explicitly enabled by whoever configures it*. In a real
project the fake is also allowed, since nothing leaves the computer. **A real
provider can still be previewed**, which sends nothing and lets its content rules
be tested. Enabling real providers requires changing both refusals in code. Code in
the same Python process can still get round any of this.

"Offline" now also rejects a fake whose own `send` was replaced.

## 5. Database upgrade

| Behaviour | How it was checked | Result |
|-----------|--------------------|--------|
| Upgrade of a database made by the committed code `a8e7d51` | Run with that code | Applies 0005 and 0006; five list commands print the same output before and after |
| From every schema version 1–5 | Tests | No existing row changes; integrity and foreign keys pass |
| **Atomic across both migrations** | A failure injected into 0005, or into 0006 | Nothing applied, **including the earlier pending migration**; a normal rerun succeeds |
| **Process killed** | After each of the 31 statements, and after each migration before commit (33 kills) | All left the old database intact and later upgraded. The suite repeats four |
| Database busy | Test | Refused; nothing applied |
| Several upgrades at once | Test | Each migration applied once |

**Not tested:** a kill during the commit itself, power loss, a full disk, and network
filesystems. For these the design relies on SQLite's guarantees.

**Compatibility.** No downgrade. Older code refuses an upgraded database (its
read-only `audit records` still ran on it). A database upgraded only to 0005
upgrades to 0006. Once 0005 or 0006 has been used on a database you keep, editing
that file would make the database be refused. Close all commands before upgrading;
an older command already running during an upgrade was not tested.

**Backup requirements** are now in the README, and a test runs its two commands
**exactly as written**.

| Finding | Evidence |
|---------|----------|
| Copying only the `.db` file loses recent commits | A copy lacked the newest row; after a killed process, an experimental copy lacked the whole table |
| SQLite's backup call and `VACUUM INTO` include them | Verified |
| **Restoring next to a leftover `-wal` silently undoes the restore** | The newer changes came back; in the experiment the integrity check still said `ok` |

**Recovery.** After a failed or killed upgrade: fix the cause and run `init-db`
again. Do not delete the `-wal` file: it may hold committed data. To go back after a
successful upgrade: move the database **and** its `-wal` and `-shm` aside, copy the
backup into place, and keep what you moved until checked. Later work exists only
there. `init-db` does not make a backup itself; adding that is worth considering.

No database of yours was opened or changed.

## 6. Testing

| Gate | Result |
|------|--------|
| `uv run ruff check .` | Passed |
| `uv run ruff format --check .` | Passed (120 files, including this report) |
| `uv run mypy` | Passed (strict, 73 source files) |
| `uv run pytest --cov --cov-fail-under=85` | **1,726 passed. Coverage 99.34%** (99.30% after step 3.1; threshold unchanged) |

131 tests are new: hardening 112, upgrade and recovery 17, gateway 2 more.

**Existing tests changed:** migration lists (`test_database_guards_m2.py`,
`test_m2_compatibility.py`); the 0005 test now stops at 0005; the keyword-rule test
passes the new revocation flag. Step 3.1 tests that assumed a "durable" budget could
enable real providers were **rewritten to require refusal**; the test for the
external-provider log rule was replaced by a stronger one for every provider; the
required-key tests now use the fake, since no real adapter can be built. The
original security test is unchanged.

### Safeguard check

Protections were disabled one at a time in temporary copies; a test had to fail.
Timing tests were excluded except for the two speed checks, so that machine load
could not produce a false catch. For database changes, tests that only count objects
were excluded.

| Group | Disabled | Caught |
|-------|----------|--------|
| Step 3.0 | 58 | 58 |
| Step 3.1 | 147 | 147 |
| This hardening | 41 | 41 |
| Restore each old slow pattern | 2 | 2 |

No catch came from a collection or setup error. The step 3.1 group ran before the
last change to the matching module, which none of its changes touch; the other
groups ran on the final code. Earlier checks aimed at rewritten code were updated,
and one was retired with the rule it tested.

Two early catches were for the **wrong reason**: my "not all-or-nothing" change was
simply broken, and removing the cache was caught by an unrelated assertion. Both
were rechecked against the intended tests, which fail correctly.

This shows the tests notice these protections being removed, not that none is
missing.

### No real calls

No provider library is installed; dependencies and lock file are unchanged. Under
`strace`, an end-to-end run without the tests' socket blocking recorded no network
system call, and 680 LLM and marketplace tests made no IPv4 or IPv6 socket,
connection or send. A deliberate local connection was recorded under the same trace.
No web search or page fetch was made.

## 7. Files changed in this pass

| Kind | Files |
|------|-------|
| Created | `db/migrations/0006_llm_source_revocation.sql`, `tests/test_llm_hardening.py`, `tests/test_llm_upgrade.py`, this report |
| Matching | `domain/marketplace.py` |
| Permission and providers | `domain/llm_policy.py`, `domain/llm.py`, `domain/retraction.py`, `llm/gateway.py`, `llm/policy.py`, `llm/registry.py`, `llm/budget.py`, `llm/execution_log.py`, `db/repositories/llm.py`, `services/evidence.py`, `services/llm_permissions.py` |
| Tests | `llm_support.py`, `test_llm_gateway.py`, `test_llm_permissions.py`, `test_llm_architecture.py`, `test_database_guards_m2.py`, `test_m2_compatibility.py` |
| Documents | `README.md`, `PROJECT_SPEC.md`, `ARCHITECTURE.md`, `DATABASE_SCHEMA.md`, `DEVELOPMENT_PLAN.md`, `MS3_IMPLEMENTATION_PLAN.md`, a notice on the step 3.1 report |

Steps 3.0 and 3.1 remain uncommitted underneath these changes.

## 8. Remaining vulnerabilities and limitations

- **Stored request text cannot yet be deleted** and has no retention period.
- A request already recorded is sent despite a later revocation or retraction.
- **A detection gap found while testing, in place before this pass:**
  `etsy.com.Then` (no space after a full stop) is read as a different address and
  is not detected. Changing it means changing the rule that keeps look-alike
  addresses such as `amazon.com.example.org` unmatched, so it was left for your
  decision.
- All step 3.0 limits remain: copied text without a link or name, look-alike or
  spaced letters, unlisted marketplaces. Name checks do not percent-decode.
- Permissions are your declarations. A grant or approval does not prove a person
  read or decided anything.
- No command exists for grants, revocation, preview or approval.
- Code in the same process can bypass the gateway; someone editing the database
  file can remove triggers.
- The matching cache keeps up to 4,096 texts in memory while the program runs.
- The 21,200-measurement case takes seconds, and timing depends on the machine.
- There is no durable budget; estimates are not guarantees.
- The key scan finds only exact values of known and `*_API_KEY` variables.
- Answers are not checked for truth.
- Tested only on Python 3.12.4, SQLite 3.45.1 and Linux.
- On case-insensitive filesystems, `*_report.md` in `.gitignore` would hide this
  report and the step 3.1 report from `git add`.

## 9. Decisions needed

| # | Decision | Recommendation |
|---|----------|----------------|
| H1 | Have you upgraded any database you keep with this branch? | Needed to choose H2 |
| H2 | Retention schema: path A or B | B unless H1 is a clear "no" |
| H3 | Store content; retention period | Store, 90 days, deletion only on command |
| H4 | Encryption | Disk and backup encryption now; no new library |
| H5 | Fix the `etsy.com.Then` gap? | Yes, as its own reviewed change |
| H6 | Accept about 1.4 s for the largest keyword request, or lower the 25,000 limit | Accept for now |
| — | Still open from step 3.1: strict keyword rule; the report ignore rule | Keep strict; add the two ignore exceptions |

## 10. Not started

Claude, Gemini and OpenAI adapters; the durable budget ledger; retention
implementation; commands; research summaries; benchmarking; web search.
