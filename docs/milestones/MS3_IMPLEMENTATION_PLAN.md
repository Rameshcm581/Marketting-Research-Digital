# Milestone 3: Implementation Plan

**Status: step 3.0 is approved. Step 3.1 (called step 4 below) is implemented and
awaiting review. Nothing later has been started.** Step 3.1 followed the
recommended answers to D2, D3, D5, D10 and D11; please confirm them. D14 was not
needed. For D15, one branch holds steps 3.0 and 3.1, both uncommitted. How step
3.1 differs from this plan is listed in its completion report. A hardening pass then
used migration number 0006, so the research tables planned as 0006 below will take a
later number. Step 3.1.1 then used 0007 for retention and the request lifecycle, so
the research tables will be 0008 or later.

Read with [MS3_ARCHITECTURE_REVIEW.md](MS3_ARCHITECTURE_REVIEW.md); finding (F) and
conflict (C) numbers refer to it. Decisions are in §10. The plan assumes the
recommended answer to each.

## 1. Scope

**In:** provider contract; gateway; routing; permissions; shared budget; Anthropic,
Google and OpenAI adapters; demand interpretation; research summaries; keyword
suggestions; offline benchmark framework.

**Out:** MS4 and later; scoring; reports; dashboard; autonomous or multi-step
agents; tool use by models; automatic fallback or retry; batch API; explicit
prompt caching; live web search (interface only).

## 2. Files

Names may be refined during design review of each step; any addition outside this
list will be reported.

### New

```text
src/publishing_research/
├── domain/
│   ├── llm.py               tasks, request, response, usage, stop reasons, errors
│   ├── money.py             integer micro-USD, price entries, worst-case estimate
│   ├── budget.py            budget period and reservation rules
│   ├── research.py          claim types, summary, suggestion and review models
│   └── benchmark.py         case, result and scoring models
├── llm/
│   ├── __init__.py
│   ├── gateway.py           the only exit
│   ├── router.py            task → provider and model
│   ├── registry.py          capabilities, prices, adapter construction
│   ├── config.py            TOML configuration and validation
│   ├── policy.py            gathers records and applies domain rules to a whole request
│   ├── prompts.py           versioned templates, delimiting, hashing
│   ├── secrets.py           key loading and redaction
│   ├── models.toml          dated registry with source URLs
│   └── providers/
│       ├── __init__.py
│       ├── base.py          adapter contract
│       ├── fake.py          deterministic adapter for tests
│       ├── anthropic_adapter.py
│       ├── google_adapter.py
│       └── openai_adapter.py
├── agents/market_research/
│   ├── __init__.py
│   ├── facts.py             deterministic fact sheet and comparability rules
│   └── checks.py            claim, citation and number checks
├── benchmarking/
│   ├── __init__.py
│   ├── cases.toml           fixed synthetic evaluation set
│   └── grading.py           deterministic graders
├── db/
│   ├── ledger.py            the ledger database
│   ├── ledger_migrations/0001_budget.sql, 0002_benchmarks.sql
│   ├── migrations/0005_llm_governance.sql, 0006_market_research.sql
│   └── repositories/llm.py, research.py, ledger.py, benchmarks.py
├── services/llm_admin.py, market_research.py, benchmarks.py
└── cli/llm.py, research.py, benchmark.py

tests/
    llm_fakes.py
    test_marketplace_ms3.py, test_llm_permissions.py, test_llm_gateway.py,
    test_llm_routing.py, test_llm_budget.py, test_llm_secrets.py,
    test_adapter_anthropic.py, test_adapter_google.py, test_adapter_openai.py,
    test_demand_facts.py, test_research_checks.py, test_market_research.py,
    test_benchmarks.py, test_ms3_migrations.py, test_cli_ms3.py

docs/milestones/
    MS3_SECURITY_MODEL.md, MS3_PROVIDER_COMPARISON.md, MS3_COST_MODEL.md,
    MS3_BENCHMARKING.md, MS3_COMPLETION_REPORT.md
```

Adapter files are not named `anthropic.py`, `google.py` or `openai.py`, to avoid
confusion with the SDK packages. `llm/providers/` is unrelated to the existing
`providers/` package of CSV importers.

### Modified

| File | Change |
|------|--------|
| `domain/marketplace.py` | More marketplace domains (F1) |
| `domain/llm_policy.py` | Inspect every transmitted source and evidence field |
| `domain/enums.py` | New vocabularies, mirrored by SQL checks |
| `config.py` | Ledger path and LLM configuration path |
| `errors.py` | LLM, policy, budget and approval errors |
| `logging_setup.py` | Keep SDK and HTTP loggers silent |
| `cli/__init__.py` | Register the new command groups |
| `pyproject.toml`, `uv.lock` | Optional extras `anthropic`, `google`, `openai`; development group installs them for tests |
| `.env.example` | Empty `ANTHROPIC_API_KEY=`, `GEMINI_API_KEY=`, `OPENAI_API_KEY=` |
| `tests/conftest.py` | Remove provider keys, endpoint, profile and logging variables; isolate home and ledger |
| `tests/test_offline_and_security.py` | C4: SDK imports allowed only in their adapter; forbid `google`, `httpx2` elsewhere; new dependency rules. **Needs explicit approval** |
| `tests/test_database_guards_m2.py`, `test_m2_compatibility.py`, `test_sample_policy.py` | Migration lists and added-table expectations only |
| `README.md`, `PROJECT_SPEC.md`, `ARCHITECTURE.md`, `DATABASE_SCHEMA.md`, `DEVELOPMENT_PLAN.md` | P7 and §6 for all providers; remove refusal fallbacks (C2) and ambient credentials (C3); MS3 criteria |

**Not modified:** migrations 0001–0004, import parsers, keyword rules, support
derivation, existing commands. `.gitignore` needs no change (TOML is not ignored).
On a case-insensitive filesystem, check that `MS3_COMPLETION_REPORT.md` is not
caught by the `*_report.md` ignore rule.

## 3. Proposed migrations

All new tables are `STRICT`; history is append-only by trigger; no secrets.

### Ledger database

One per user (`PR_LLM_LEDGER_PATH`; default in the user's data folder, outside any
repository), with its own migration series run by the existing migrator.

| Table | Key columns | Database-enforced rules |
|-------|-------------|-------------------------|
| `llm_reservations` | call ID, month (`YYYY-MM`, UTC), provider, model, task, prompt ID, version and hash, payload hash, price entry and its verification date, estimated micro-USD, budget limit in force, plan ID, approval time, research database reference | Insert refused when committed spend + estimate > limit + that month's overrides |
| `llm_outcomes` | call ID, status, may-have-been-processed, model reported, request ID, input, output, cached and reasoning tokens (**NULL when not reported**), computed micro-USD (NULL when unknown), cost basis, latency, time | One final outcome per call |
| `budget_overrides` | month, extra micro-USD, reason, time | Non-blank reason; positive amount |
| `benchmark_runs`, `benchmark_results` (0002) | dataset version and hash, prompt hash, model, per-case output, grades, tokens, cost, latency | No reference to any research project |

**Committed spend** for a month = for each call, the usage-computed cost if known,
otherwise the full reservation; released calls count zero.

### Research database

| Migration | Table | Key columns and rules |
|-----------|-------|-----------------------|
| 0005 | `llm_evidence_grants` | evidence ID, text hash shown to the user, basis, time. Evidence and source must be unretracted, source allowed, not marketplace |
| 0005 | `llm_grant_revocations` | grant ID, reason, time |
| 0005 | `llm_requests` | project, task, provider, model, ledger call ID, prompt ID, version and hash, exact payload and hash, time. Project must not be a sample for a real provider |
| 0005 | `llm_request_evidence` | request, evidence ID. Same project; active; granted; source allowed |
| 0005 | `llm_request_keywords` | request, keyword ID. Same project |
| 0006 | `research_summaries` | request, research question, model-stated confidence with explanation, generated time |
| 0006 | `summary_claims` | summary, claim type, text, check result and reason |
| 0006 | `claim_evidence` | claim, evidence ID (must be among those sent), role `supports` or `contradicts` |
| 0006 | `summary_reviews` | summary, decision (`accepted`, `rejected`), note, time. Latest wins; history kept |
| 0006 | `keyword_suggestions` | request, phrase, rationale, claim type fixed to `hypothesis`. **No link to `keywords` or `keyword_metrics`** |

Database rules repeat the application's checks as a backstop; they cannot judge
text content or verify what a caller records.

## 4. Behaviour

### Configuration (TOML)

```toml
[llm]
enabled = false                 # nothing can be called until this is true

[llm.providers.google]
enabled = false
paid_tier_confirmed = false     # required before any Google call

[llm.tasks.research_summary]
provider = ""                   # no default is chosen before benchmarking
model = ""

[llm.fallback]
enabled = false                 # MS3 rejects true

[llm.budget]
monthly_usd = "20.00"
require_approval = true         # MS3 rejects false
```

Resolution: command option, then task entry, then configured default. If nothing
resolves, or the pair is not in the registry, enabled and capable, the request
fails. The application never substitutes. A command override is recorded.

MS3 tasks: `research_summary`, `demand_interpretation`, `keyword_expansion`.
`keyword_classification`, `evidence_extraction` and `opportunity_analysis` exist
only as benchmark tasks (C12, C13).

### Approval and budget

1. `--plan` performs selection, policy and rendering, then shows provider, model,
   record IDs, **the exact text to be sent**, price entry, worst-case cost and
   budget remaining, with a **plan ID**. Nothing is sent.
2. `--approve PLAN_ID` rebuilds the request. Any change in data, permission,
   retraction, model, price or limit gives a different ID and stops.
3. Under the ledger write lock, reserve the worst case, then call.

| Matter | Rule |
|--------|------|
| Estimate | Input bound = UTF-8 bytes of everything sent plus a fixed overhead; output bound = the maximum output tokens; highest applicable tier; safety margin. A conservative estimate, **not a guarantee** |
| Size cap | Requests capped well below every long-context tier |
| No token-count API calls | Counting would itself send the content |
| Retries | None automatic. SDK retries set to zero |
| Duplicates | An identical payload to the same model that is pending or succeeded is refused unless `--repeat "reason"` |
| Release | Only when nothing was sent, or the provider rejected the request (HTTP 400, 401, 403, 404, 413, 429). **That those are not billed is an assumption** (D9) |
| Timeouts, connection errors, 5xx | The full reservation stays counted; cost marked unknown |
| Missing usage | Stored as NULL; never invented; the reservation stays counted |
| Overrun | Recorded and reported; later calls see the true total |
| Month | Calendar month in UTC; provider billing periods may differ |
| Override | `llm budget override --amount --reason`, for the current month only, append-only |
| Scope | Only calls made by this application. Also set limits in each provider account |

Before each adapter's first live call, confirm that reasoning or thinking tokens
count inside the maximum output setting (found documented for OpenAI only),
whether idempotency keys exist (not checked for Google) and how timed-out
requests are billed.

### Research workflows

**Fact sheet first, in code.** For the selected records it computes figures,
units, countries, periods, sources and dates, and marks what is missing or not
comparable:

- relative interest is compared only within one export; never with another export
  or with search volume;
- search volumes are compared only with the same unit, country and period;
- conflicting values for the same keyword, country and period are listed as
  contradictions;
- zeros and unfinished periods carry their existing warnings.

With nothing permitted or comparable, the result is "insufficient evidence" and
**no model is called**.

**Claims.** Each is `source_fact`, `interpretation`, `estimate`, `assumption`,
`hypothesis` or `missing_information`.

| Check | Failure |
|-------|---------|
| Output matches the schema | Whole response rejected |
| Every cited ID was sent in this request | Whole response rejected |
| `source_fact` and `interpretation` cite at least one ID | Claim marked rejected |
| Every number in a claim appears in its cited records or computed facts | Claim marked unsupported |
| Search or volume wording attached to relative-interest evidence | Claim marked unsupported |
| A model-written `estimate` | Shown as a model estimate; never usable as data |

Rejected and unsupported claims are kept for audit and shown as such, never among
findings. Checks cannot show that a cited record **says what the claim says**.
Every summary is "unreviewed" until a person decides. A summary shows as **stale**
(derived, not stored) when cited evidence is retracted or its grant revoked.
Summaries are never evidence and never create sources.

**Keyword suggestions** are hypotheses in their own table, listed separately,
without volumes, tiers or support. Any figure in a suggestion rejects it.
Duplicates of existing keywords are marked, not merged.

### CLI

```text
llm providers | models | config | usage | budget [show|override]
llm permission preview EVIDENCE_ID | grant EVIDENCE_ID --basis | revoke GRANT_ID --reason | list PROJECT_ID
research facts PROJECT_ID                      (offline, no model)
research summarize|interpret|suggest PROJECT_ID ... --plan | --approve PLAN_ID
research summaries PROJECT_ID | show ID | review ID --accept|--reject --note
benchmark list | run --plan | run --approve PLAN_ID | compare RUN_ID...
```

All follow the existing `argparse` conventions. `research facts` gives useful
output with no key and no model.

### Benchmarking

- Fixed, versioned **synthetic** set in TOML covering the six requested tasks;
  proposed five cases each. No marketplace or real research content.
- Same cases and instructions for every model; adapters differ only where the API
  requires it, and the difference is recorded.
- Graded in code where possible: expected labels and IDs, schema validity,
  unsupported numbers, unknown IDs, latency, tokens, computed cost.
- Reasoning quality needs a person: a blind rubric sheet with provider names
  hidden. **No model grades another** in MS3.
- Results show per-case detail and sample size. No automatic winner and no change
  to configuration. Thirty cases cannot establish a general ranking.
- A live run is planned, approved and budgeted like any call. Tests use the fake
  adapter only.

## 5. Implementation sequence

Each step ends with the four quality gates, a safeguard check on what it adds
(disable each protection and confirm a test fails), a report, and **a stop for
your approval**. No commit or push without approval. Sizes are relative.

| Step | Content | Exit criteria | Size |
|------|---------|---------------|------|
| **3.0** Safeguard fix | F1: more domains; scan title, publisher, excerpt and method note at send time | Every probe in review §4.1 is blocked, including the words-only Amazon case (the approval added name matching for six marketplaces). Text with no link or name remains undetectable. The evidence text check has no caller until step 4 | S |
| **4** Foundation | Contract, domain models, fake adapter, registry, TOML config, **deny-by-default gate**, evidence grants, keyword rule, migration 0005, test isolation, C4 | Blocked content never reaches the fake; every denial reason tested; no real adapter exists | L |
| **5** Adapters | One at a time: Anthropic, Google, OpenAI. Optional extras; SDKs run against an in-memory transport | Normalisation, errors, retries off, fixed endpoint, explicit key; adapters **cannot be reached from the CLI** | L |
| **6** Routing and budget | Ledger and its 0001; plan and approval; reservation; usage; overrides; `llm` commands | Concurrent processes cannot exceed the budget; no substitution; no duplicate | L |
| **7** Security review | End-to-end tests of §5 of the brief across all adapters; secret redaction; `MS3_SECURITY_MODEL.md` | Safeguard check complete. **First point at which a live smoke test may be requested** | M |
| **8** Research | Fact sheet, checks, migration 0006, summaries, interpretation, suggestions, reviews | Unsupported claims never appear as findings; suggestions never gain support; offline facts work | L |
| **9** Benchmarking | Ledger 0002, cases, graders, comparison, blind rubric | Runs fully on the fake; live run requires separate approval | M |
| **10** Final | All gates, upgrade tests from real earlier code, offline trace, package inspection, documents, completion report | Report states what is untested live | M |
| Search | Interface and disabled stub only (in step 4); no network | Enabling it fails with an explanation | S |

**Difference from the requested order (C11):** the policy gate is built in step 4,
before any real adapter. Step 7 then verifies it end to end.

**Live calls** (each needs its own approval, with a stated cost ceiling): (a) one
tiny synthetic smoke request per provider after step 7, to confirm model access,
structured output, usage fields and model names; (b) the benchmark after step 9.
Re-verify prices and deprecations immediately before each.

## 6. Testing plan

Offline always: sockets blocked; provider variables removed; home and ledger
isolated; fakes and in-memory transports; data in Python or TOML. A traced run
confirms no IPv4 or IPv6 use, as before.

| Area | Tests |
|------|-------|
| Providers | Registration; unknown or disabled provider, model or capability; each error class; timeout; rate limit; zero retries; normalised response; missing usage; refusal; truncation; invalid schema; **model mismatch** |
| Routing | Precedence; invalid pairs; independent disabling; no substitution on any failure; override recorded; fallback setting rejected |
| Security | Marketplace in each field and by flag; each retraction; unknown and prohibited permission; no grant, revoked grant, changed text; imported keyword from a blocked source; sample project; one blocked item fails the request; **the fake receives nothing**; foreign, unsent and invented IDs |
| Secrets | Sentinel keys searched for in output, logs, errors, tracebacks, both databases and stored payloads; one provider's key never given to another adapter; ambient variables and profiles ignored; debug logging refused |
| Isolation | Adapters have no database access; import rules; only the gateway reaches the registry |
| Budget | Shared across providers and across research databases; month boundary; exact limit; **parallel processes**; crash between reserve and settle; unknown usage; release rules; override; duplicate protection; integer arithmetic; stale or missing price |
| Research | Fact sheet comparability and contradictions; every claim check; insufficient evidence makes no call; stale summaries; suggestions never support a keyword, including after a matching import; injected instructions in an excerpt change nothing structural |
| Benchmarks | Fixed set hash; graders against known answers; persistence; separation from projects; cost recording; refusal to run without approval |
| Migrations | Upgrade from databases made by real MS1, MS2 and `a8e7d51` code; rows and listings unchanged; failed upgrade leaves nothing; new triggers; append-only; ledger upgrades |
| Regression | All 1,046 existing tests; coverage at least 85% (threshold unchanged) |

**What these tests will not show:** that real APIs behave as documented, that
model output is accurate or useful, or that estimates match invoices.

## 7. Dependencies

`anthropic`, `google-genai`, `openai` as **optional extras**, imported only when
used. Exact versions are chosen at step 5, locked, and their dependency trees
reviewed and reported before being added. Their latest version numbers were not
established in this review. Google's SDK documents breaking changes in version 3;
the version bound will be set after inspecting it.

## 8. Documentation

Each later document is written in the step that implements it. Each statement is
labelled: **implemented and tested offline**, **documented by the provider**, or
**verified by an approved live call**. Nothing gets the third label until such a
call has happened.

## 9. Work needed from you

- Provider accounts and keys for whichever providers you want live, set in your
  shell or `.env`. **Never paste a key into chat.**
- Spend limits in each provider account.
- Reading the providers' terms, and any marketplace or data-provider licence that
  affects what you mark as allowed.
- Grading the blind benchmark rubric.

## 10. Unresolved decisions

| # | Decision | Recommendation | Needed before |
|---|----------|----------------|---------------|
| D1 | Fix the marketplace gap first? Which domains to add? | Yes, as step 3.0. Add at least `payhip.com`, `gumroad.com`, `society6.com`, `zazzle.com`; name any others you use | 3.0 |
| D2 | Evidence permission: explicit grant per record, or inherit from the source? | **Explicit grant** | 4 |
| D3 | Existing sources are `unknown`. Keep "retract and add again", or allow append-only permission changes? | Keep retract and add again for now | 4 |
| D4 | One ledger file per user, or a budget per research database? | **One ledger per user**; deleting or moving it resets what the app knows, so account limits remain essential | 6 |
| D5 | Web search | **Interface only**; no live search in MS3 | 4 |
| D6 | Suggestions in a separate table? Add a way to adopt one as a keyword? | Separate table; no adoption in MS3 | 8 |
| D7 | Which providers and candidate models? All three at once, or one first? | Review §9 shortlist; all three adapters, built one at a time. **No default until you have seen benchmark results** | 5 |
| D8 | Will each account you use be a paid API account? Exclude models with 30-day retention? | Require paid tier for Google with a recorded confirmation; exclude Fable and Mythos | 5 |
| D9 | Release reservations for rejected (4xx) requests, assuming no charge? | Yes, recorded as an assumption; otherwise count every attempt | 6 |
| D10 | Store the exact text sent? | Yes, in the research database: needed to audit and reproduce. It makes that file more sensitive | 4 |
| D11 | May sample projects use real providers? | No; fake provider only | 4 |
| D12 | Optional extras, or required dependencies? | Optional extras | 5 |
| D13 | Allow `ant auth login` profiles as well as keys? | No; explicit keys only | 5 |
| D14 | Approve editing the security test as in C4? | Required to use any SDK | 4 |
| D15 | Work on `main`, or a branch per step? | A branch per step, merged after approval | 3.0 |

## 11. Approval

Reply with approval of the plan, or with changes, and your answers to the
decisions. Approving this plan authorises **only the step you name**. It does not
authorise API calls, commits or pushes.
