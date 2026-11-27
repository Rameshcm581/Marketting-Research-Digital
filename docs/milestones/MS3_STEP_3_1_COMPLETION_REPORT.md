# Milestone 3, Step 3.1: Completion Report

**Shared LLM foundation and permission enforcement. Awaiting review.**

> **Partly superseded** by [the hardening report](MS3_STEP_3_1_HARDENING_REPORT.md).
> In particular: the slow matching and the budget-based refusal of real providers
> described below have been changed; there was no way to revoke a source's
> permission, which this report did not say; and its advice to back up the database
> missed that copying only the `.db` file can lose data.

| | |
|---|---|
| Date | 2026-11-27 |
| Branch | `security/ms3-step-3-0-marketplace-protection` (the name refers to step 3.0; it holds 3.0 and 3.1) |
| Base | commit `a8e7d51` |
| Committed or pushed | **Nothing.** All of steps 3.0 and 3.1 is uncommitted |
| Real provider calls | **None** (section 9) |
| Real adapters, SDKs, new dependencies | **None** |

This is "step 4, Foundation" in the implementation plan.

## 1. Result

All seven objectives are built and tested against an offline fake provider.
**Nothing a user can run reaches the gateway:** there is no command for it, and a
test requires that no other part of the application imports the `llm` package.

| Objective | Where |
|-----------|-------|
| Request and response contracts | `domain/llm.py` |
| LLM Gateway | `llm/gateway.py` |
| Provider registry and configuration | `llm/registry.py`, `llm/config.py` |
| Central permission enforcement | `llm/policy.py`, rules in `domain/llm_policy.py` |
| Preview and cost estimate | `LLMGateway.preview`, `domain/money.py` |
| Fake provider | `llm/providers/fake.py` |
| Execution logging | `llm/execution_log.py`, migration 0005 |

Two things are interfaces only: the **budget** (an in-memory implementation that
is forgotten when the program ends) and **real providers** (none).

## 2. Architecture

```text
caller ── RequestSpec: project, task, record IDs, own question, optional provider+model
   │
LLMGateway.preview                      LLMGateway.execute(spec, approval)
   route (never substitutes)              route; external needs durable budget + database log
   permitted_content (all rules)          ┌ one write transaction ─────────────────┐
   fixed prompt + records as JSON         │ rebuild everything; approval must match │
   key scan, size limits                  │ create adapter, reserve budget, log     │
   price, worst-case cost                 └─────────────────────────────────────────┘
   plan ID                                one adapter.send, no database lock held
   (no adapter, nothing recorded)         check result, redact keys, settle, log outcome
```

- **Contract.** A caller names records by ID. `RequestSpec` has no field for
  third-party text or for skipping a check. Its only free text is a question of up
  to 500 characters.
- **Exact preview.** The adapter receives one object, `ProviderRequest`: model,
  system instructions, user prompt, output limit. The preview carries that same
  object and its canonical text, which is also what the log stores. Timeout is a
  transport setting, shown separately.
- **Data sent.** For evidence: its own fields, plus its source's type, title,
  collection date and country. **Not** sent: address, reference, publisher,
  permission basis, grant basis or project name. For the project: category, niche,
  audience, country, language and format.
- **Approval.** The plan ID covers content, permissions (grant IDs and text
  hashes), price entry, estimate, timeout, budget limit and attempt number. Any
  change voids it. After one use the attempt number moves on, so one approval
  sends once, including when the call fails. The approved cost must also match.
- **Estimate.** Input bound = UTF-8 bytes of both texts + 500; output = the
  maximum allowed; plus 20%, in whole micro-dollars. A price must be the only one
  in force and verified within 30 days.
- **Provider kinds.** `offline` is accepted only for the exact built-in
  `FakeProvider` class, checked on the object itself, so a subclass is refused.
  The fake's misbehaviours are a fixed list; it cannot be given code to run.
- **Configuration (TOML).** Off by default. `fallback.enabled = true` and
  `require_approval = false` are refused. There is no retry, key, endpoint or
  key-variable setting. Errors never repeat a value.
- **Routing.** The caller's provider and model, else the task's configured pair,
  else an error.
- **Keys.** Environment variables of the running process only (`.env` is not read
  for keys). Each registered provider has its own variable and receives only that
  key.
- **Errors.** Adapters raise `ProviderFailure`, which has no free text. Any other
  exception is replaced by `provider_error`; the original is not chained.
- **Response checks.** Exact result type, revalidated; same model as requested;
  completed; not empty. Unreported token counts stay empty. A call that was made
  never releases its reservation; without full usage, or after a model mismatch,
  the whole estimate stays counted.

## 3. Security enforcement points

Every check runs inside `preview` and again inside `execute`. All denials are
collected, and **one denial refuses the whole request**.

| Required check | Rule | Database backstop |
|----------------|------|-------------------|
| Source permission | Only `allowed` with a basis; unknown and prohibited refused | Yes |
| Source retraction | Refused, whatever the permission | Yes |
| Evidence permission | **Per-record grant** for the exact text; none means refused; revocable; at most one live grant | Yes (not the text itself) |
| Evidence retraction | Refused, whatever the grant | Yes |
| Marketplace | Step 3.0 rules on every source and evidence record at request time, ahead of any permission; links also refused in niche, audience, question and keyword text; then a final scan of every string to be sent | Stored mark only |
| Imported keyword provenance | The import's source must exist and be permitted; `llm_generated` refused | Yes |
| Associated sources | **Every** source that supplied or measured a keyword, whatever its origin | Yes |
| Sample and synthetic | External providers refused for sample projects and, separately, for each synthetic record | Yes |
| Project | Archived refused; records of other projects are "not found" | Yes |
| Interpretation without evidence | `research_summary` and `demand_interpretation` need evidence | No |
| API keys | Content containing any registered key or any `*_API_KEY` value is refused; keys are removed from answers | No |

**How bypass is prevented, and how far.** The gateway has no option to skip a
check. Tests require that only the gateway uses the registry and calls `send` or
`create_adapter`, that adapters import nothing from the application except the
pure `domain.llm*` modules and each other (and not `sqlite3`, `os` or `pathlib`),
and that no provider or network library is imported. Python cannot
make bypass impossible: these make it a visible code change that fails a test.

**Timing.** The permission check, budget reservation and log entry happen in one
write transaction, so no retraction or revocation can occur between them.

**Logs** hold record IDs, counts, fixed reasons and a shortened plan ID. They never
hold content or keys. Denied content is not stored anywhere.

## 4. Database changes

One new migration: `0005_llm_governance.sql`. **0001–0004 are unchanged** (their
checksums are tested).

**Why it was necessary:** "unknown evidence permission must be denied" needs a
stored permission for each record, which no existing table can hold. The record of
requests uses the same migration.

- Six new tables: `llm_evidence_grants`, `llm_grant_revocations`, `llm_requests`,
  `llm_request_evidence`, `llm_request_keywords`, `llm_request_outcomes`.
- 17 triggers: five permission rules, and no update or delete on all six tables.
  `plan_id` is unique.
- No existing table, trigger, column or row changes. No column holds a key.

**Effect on your databases.** After this code, every command on an existing
research database asks you to run `init-db`. After that, the committed code
(`a8e7d51`) **refuses the database**. Back up first. No existing database of yours
was opened or changed in this step. Migration 0005 can still be edited until it is
committed or used on a database you keep.

**Upgrade check:** a database created by the actual `a8e7d51` code was upgraded.
`project list`, `source list`, `evidence list` and `keywords list` printed the same
output before and after, and the old code then refused it.

## 5. Files

### Step 3.1: created

| File | Content |
|------|---------|
| `src/publishing_research/domain/llm.py`, `llm_payload.py`, `money.py` | Contracts, sent form, money |
| `src/publishing_research/llm/__init__.py`, `gateway.py`, `policy.py`, `prompts.py`, `registry.py`, `config.py`, `secrets.py`, `budget.py`, `execution_log.py` | Gateway package |
| `src/publishing_research/llm/providers/__init__.py`, `base.py`, `fake.py` | Contract and fake |
| `src/publishing_research/db/migrations/0005_llm_governance.sql`, `db/repositories/llm.py` | Storage |
| `src/publishing_research/services/llm_permissions.py` | Preview, grant, revoke, list |
| `tests/llm_support.py`, `test_llm_permissions.py`, `test_llm_gateway.py`, `test_llm_config_registry.py`, `test_llm_architecture.py` | Tests |
| `docs/milestones/MS3_STEP_3_1_COMPLETION_REPORT.md` | This report |

### Step 3.1: modified

| File | Change |
|------|--------|
| `domain/llm_policy.py` (also changed in 3.0) | Sample/synthetic, grant, own-words and keyword rules |
| `errors.py` | LLM error types |
| `tests/conftest.py` | Tests also remove provider variables and every `*_API_KEY` |
| `tests/test_database_guards_m2.py`, `test_m2_compatibility.py` | Migration list and added tables |
| `tests/test_sample_policy.py` | The 0004 test now stops at 0004, so it checks what it did before |
| `README.md`, `PROJECT_SPEC.md`, `ARCHITECTURE.md`, `DATABASE_SCHEMA.md`, `DEVELOPMENT_PLAN.md`, `docs/milestones/MS3_IMPLEMENTATION_PLAN.md` | Documentation |

`ARCHITECTURE.md` §6 no longer allows refusal fallbacks. The rest of its older
Claude-only text is marked as superseded.

### Step 3.0 (approved, still uncommitted on the same branch)

`domain/marketplace.py`, `domain/evidence.py`, `domain/llm_policy.py`,
`cli/evidence.py`, `tests/test_marketplace_protection.py`, documentation, and
`docs/milestones/MS3_ARCHITECTURE_REVIEW.md`.

Unchanged: `pyproject.toml`, `uv.lock`, `.env.example`, `.gitignore`, sample data
and `tests/test_offline_and_security.py`.

## 6. Tests and results

| Gate | Result |
|------|--------|
| `uv run ruff check .` | Passed |
| `uv run ruff format --check .` | Passed (117 files) |
| `uv run mypy` | Passed (strict, 73 source files) |
| `uv run pytest --cov --cov-fail-under=85` | **1,595 passed. Coverage 99.30%** (99.10% after step 3.0) |

329 tests are new: permissions 92, gateway 143, settings, registry and money 78,
architecture and migration 16. All 1,266 earlier tests pass.

| Requested test | Covered by |
|----------------|------------|
| Earlier marketplace bypasses | Each one **at the gateway**, with a grant forced in as if older rules had accepted it; also as keyword sources. The 220 step 3.0 tests remain |
| Retracted sources and evidence, blocked evidence, unknown permissions | `test_llm_permissions.py` |
| Keywords linked to blocked sources | Imported and user keywords; unknown, prohibited, marketplace, retracted |
| Mixed allowed and blocked | Whole request refused, every reason listed |
| Synthetic projects | Fake allowed; stand-in external provider refused |
| Invalid provider configuration | Settings and registration cases |
| Fake execution | Success and every one of its failure behaviours: one attempt, no substitute |
| Exact preview | What the fake received equals what was previewed and what was logged |
| API keys never in logs | Each fake behaviour: output, logs, errors, full traceback chain, preview, response, every database row. Includes a "library" error and an answer that repeat the key |

"External provider" in tests means an in-memory stand-in with no network code.

### Safeguard check

148 protections were disabled one at a time in temporary copies; the project files
were verified unchanged. For database trigger changes the test that counts triggers
was left out, so each catch had to come from behaviour.

- **First run: 10 were not caught.** Six were database rules that earlier schema
  rules normally make unreachable; three were real test gaps (a price change with
  unchanged cost, the keyword import-source rule, a race in the budget); one was
  hidden by a second check. One of my tests was also **misleading**: it appeared to
  test synthetic content but was refused for being in another project.
- Tests were added or corrected. **Final run: all 148 caught**, each by a failing
  test and none by a collection or setup error.

This shows that the tests notice the removal of these protections. It does not
show that no protection is missing.

### Found and fixed during review

| Problem | Fix |
|---------|-----|
| Budget reservations were keyed by plan ID, so identical data in two research databases would collide in a shared ledger | A random ID per reservation |
| Some malformed results could raise an unexpected error and leave no outcome | Any validation error means "invalid response" |
| A replacement execution log could silently drop the audit trail and single use | External providers require the database log |
| The key scan knew only registered providers | It covers every `*_API_KEY` variable |

## 7. Differences from the plan, and decisions to confirm

| Item | What was done |
|------|---------------|
| D2 | Explicit grant for each evidence record (recommended answer) |
| D3 | No change to how source permission works: retract and add again |
| D5 | No search interface was added at all; the objectives did not ask for it |
| D10 | **The exact text of each approved request is stored** (recommended answer). Confirm: it cannot be deleted |
| D11 | Sample projects: fake only |
| D14 | Not needed: no SDK. The existing security test is untouched; new tests add stricter rules |
| Outcomes | `llm_request_outcomes` is in the research database. The plan's cost ledger comes later; it can link by plan ID |
| Not created | `router.py` (routing is inside the gateway), `models.toml` (no real model is registered, so no real price is recorded), commands |
| Paid-tier setting | Left to the adapter step |

## 8. Remaining vulnerabilities and limitations

### Decision for you: the strict keyword rule

A keyword is refused if **any** associated source is retracted or unpermitted, as
the plan states. But retracting and re-adding is the only way to change a source's
permission. So **keywords first imported without permission can never be sent**,
even after the file is imported again with permission (tested). The safe choice is
to keep this until you decide. A possible relaxation: ignore a retracted,
non-marketplace source when an active permitted source also supplies the keyword.
That would also ignore retractions made because the data was wrong or
unauthorised, which the system cannot tell apart.

### Permission and content

- **Declarations are trusted.** `allowed` and its basis are your statement.
- **A grant does not prove anyone read the text.** Code can compute the hash.
- **An approval does not prove a person approved.** Code can preview and execute in
  one go. A future command must collect the decision from you.
- **Marketplace text without a link or name cannot be recognised.** All step 3.0
  limits remain. Your own niche, audience, question and own keywords may **name** a
  marketplace, and copied text pasted into them without a link would pass. The
  preview is the safeguard there.
- **Keyword provenance is incomplete in one case:** a file that held a phrase but
  stored no number for it leaves no link. A user's own keyword with no linked
  source is permitted.
- Keywords need no individual grant; they depend on their sources and the preview.
- A retraction or revocation **after** the log entry cannot recall a request.

### Enforcement boundaries

- Python code in the same process can bypass the gateway, replace the fake's
  methods, claim a budget is durable, or build an adapter directly.
- Someone who can edit the database file can remove triggers. Triggers do not
  apply marketplace name or link rules and cannot check text or hashes.
- The key scan finds only exact values of `*_API_KEY` variables and registered
  keys. Other tokens, keys from elsewhere, or encoded or split keys are not found.
  Keys remain in process memory.
- A future SDK may log requests or read ambient settings itself. That must be
  handled and tested with each adapter.

### Budget and cost

- **There is no real budget yet.** The in-memory one is not monthly, not shared and
  not saved. This is why external providers are refused. That refusal relies on the
  budget stating truthfully that it is durable.
- Estimates are not guarantees. The fake's prices are invented.
- Identical content can be sent again after a new preview and approval. The plan's
  duplicate refusal belongs to the budget step.

### Data and reliability

- **The research database now holds the exact sent text**, unencrypted and
  append-only. It stays after the source is retracted. Protect and back up that
  file accordingly.
- A crash can leave a request with no outcome; treat it as possibly sent. If saving
  the outcome fails after a successful call, you get an error and lose the answer.
- **Slow worst case.** For 40 records of 4,000 characters, normal prose took 0.2
  seconds. Text with long dotted runs and no spaces took about **18 seconds**,
  during which `execute` holds the write lock; other writers give up after 5
  seconds. The cause is the link-matching pattern from step 3.0 and earlier. An
  oversized request is also scanned in full before it is rejected. This only slows
  or interrupts your own commands, but the matcher should be made linear before
  there is a user-facing command.
- **Answers are not checked for truth.** Citation, number and claim checks are a
  later step. Nothing stores or uses an answer today.
- No command exists to preview or grant evidence; only the Python service.
- Prompts are first versions and have never been tried with a model.
- Tested on Python 3.12.4 and Linux only.

### Repository

- On a **case-insensitive** filesystem (the usual macOS and Windows defaults),
  `.gitignore`'s `*_report.md` rule would hide this report from `git add`. On Linux
  it is tracked. Fixing it means changing the approved ignore exceptions, so it was
  left for you to decide.

## 9. No real provider API calls

No real provider API was called, and no web request was made in this step.

| Evidence | Result |
|----------|--------|
| Provider libraries in the environment (`anthropic`, `openai`, Google, `httpx`, `requests`, `litellm`) | None installed |
| Dependencies and lock file | Unchanged |
| Source imports of network, provider, subprocess or dynamic-import modules (tested) | None |
| Registered providers shipped | The fake only |
| Network system calls (`strace`) during an end-to-end run **without** the tests' socket blocking | None recorded |
| Same trace over the 329 new tests | No IPv4 or IPv6 socket, connection or send |
| Control: a deliberate local connection under the same trace | Recorded, so the trace works |

The trace covers those runs, not every possible use of the code.

## 10. Not started

Claude, Gemini and OpenAI adapters; any SDK; the durable budget ledger; commands;
migration 0006; research summaries; benchmarking; web search.
