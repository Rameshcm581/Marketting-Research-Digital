# Milestone 3: Architecture Review

**Status: proposal. Nothing in this document is implemented.**

| | |
|---|---|
| Date | 2026-11-26 |
| Reviewed code | commit `a8e7d51`, `main` |
| Baseline, rerun for this review | 1,046 tests passed, 99.09% coverage; ruff, format and strict mypy clean |
| Migrations | 0001–0004 present; not modified |
| Provider facts | Read from official documentation on 2026-11-26. **No provider API was called. No SDK was installed.** |

Companion document: [MS3_IMPLEMENTATION_PLAN.md](MS3_IMPLEMENTATION_PLAN.md).

## 1. Summary

The existing design is a good base: layered packages, append-only provenance,
derived standing, deny-by-default LLM permission and offline tests. Five findings
need attention before or during Milestone 3.

| # | Finding | Severity |
|---|---------|----------|
| F1 | The marketplace safeguard has gaps. **A Payhip source can be marked `allowed` and passes the policy today** | Blocker before any model call |
| F2 | There is no permission for individual evidence records, and imported keyword text has no permission rule | Blocker |
| F3 | A monthly budget stored in the research database would be **per database file**, not combined | Design change |
| F4 | Each provider's built-in web search puts results into the model before this application can check them; Google's grounding terms also forbid analysing or caching results beyond narrow purposes | Recommend not building search in MS3 |
| F5 | `research_runs.agent` has a fixed `CHECK` list, so it cannot record a new run type without rebuilding a referenced table | Design change |

Nothing in the current application calls a model, so F1 and F2 have sent nothing.

## 2. Existing architecture

```text
cli ──> services ──> agents (rules)        providers/ (CSV importers; not AI providers)
            │ └────> providers
            └──────> db ──> SQLite
all of the above ──> domain (pure Pydantic models and rules)
```

| Property | How it works today |
|----------|--------------------|
| Layering | Enforced by `tests/test_offline_and_security.py`: import directions, SQL only in `db/` |
| Transactions | Services own them; one connection per unit of work; writes use `BEGIN IMMEDIATE` |
| History | Sources, evidence, keywords, metric links, ideas, imports, retractions and overrides are append-only by trigger |
| Standing | Retraction and keyword support are derived when read, never stored |
| LLM policy | `domain/llm_policy.llm_block_reason(source, retracted=)`; `SourceRecord.llm_block_reason` supplies retraction |
| Migrations | Numbered, checksummed, applied together in one transaction with foreign keys on; no down-migrations |
| Errors | `ResearchAssistantError` family; the CLI prints them without a traceback |
| Configuration | `pydantic-settings`, `PR_` prefix, optional `.env` |
| Offline | Tests replace `socket.connect`, `connect_ex` and `getaddrinfo`; source may not import network or LLM libraries |

## 3. Reusable components

| Component | Reuse in MS3 | Change |
|-----------|--------------|--------|
| `sources`, `evidence`, `retractions` and their services | The only source and evidence system | None to tables |
| `domain/llm_policy.py` | Core of the send decision | Extend (F1, F2) |
| `domain/marketplace.py` | Link recognition | Add domains; apply to more fields |
| `SourceRecord`, `EvidenceRecord` | Current standing | None |
| `domain/keyword.supports` | The only definition of keyword support | None |
| `services/keywords` read model | Facts for demand interpretation | Read only |
| `domain/metrics.py` | Keeps relative interest apart from search volume | None |
| `Database`, migrator | Storage and upgrades | Reused for a second, ledger database |
| `insert_row`, `to_model` | Repositories | None |
| `DomainModel`, validators | Request, response and claim models | None |
| CLI registration, `print_banner`, control-character filtering | New command groups | None to existing commands |
| `EvidenceClassification` (`observed`, `reported`, `estimate`) | Describes **evidence only** | Claim types are a separate list; models never set evidence fields |

## 4. Gaps

### 4.1 Marketplace protection (F1)

**Update: addressed in step 3.0**, awaiting review. The table below records the
behaviour of commit `a8e7d51`. Current rules and remaining limits are in
`README.md`, "Marketplace content".

Checked on 2026-11-26 by calling the existing functions with made-up sources. All
had `llm_use_permission = allowed`.

| Made-up input | Result today |
|---------------|--------------|
| Etsy link as the source URL (control) | Rejected correctly |
| Payhip link in the URL, or in the reference | **May be sent** |
| Gumroad link as the URL | **May be sent** |
| Amazon link in the **title** | **May be sent** |
| `etsy.com` in the **publisher** | **May be sent** |
| "Amazon bestseller list, copied" in words | **May be sent** |
| Evidence excerpt containing an Amazon link | Accepted; the policy never reads evidence text |

Causes: `payhip.com`, `gumroad.com`, `society6.com`, `zazzle.com` and others are
not listed; only `url` and `reference` are inspected.

**What can and cannot be guaranteed.** The requirement says marketplace content is
permanently blocked. Software can block flagged sources and recognisable links in
every transmitted string. It **cannot recognise copied marketplace text that
contains no link**, and domain lists are never complete. The real protections must
therefore be: unknown means denied, an explicit permission with a written basis,
and (recommended) a per-record grant made after reading the exact text (4.2).

### 4.2 Evidence permission (F2)

Permission exists only on sources, and sources are immutable. Evidence inherits it
silently: any excerpt added later to an `allowed` source would be sendable,
including pasted marketplace text.

"Unknown permission must mean denied" cannot be met for evidence without a
record of its permission. **Recommended:** an append-only grant per evidence
record, given by the user after the exact text is shown. Effective permission
requires all of:

1. the record and its source exist in the same project;
2. neither is retracted;
3. the source passes `llm_block_reason` (allowed, with a basis, not marketplace);
4. an unrevoked grant exists for that evidence record;
5. no transmitted field of the source or evidence contains a marketplace link;
6. the project is not a sample project, when the provider is a real one.

**Consequence for existing data.** Every source recorded so far defaults to
`unknown`. Because sources are immutable, making one sendable means retracting it
and adding or importing it again with a permission. That is safe but laborious. An
append-only permission change for sources would be easier but widens an MS1 rule;
it is listed as a decision, not proposed.

### 4.3 Keyword text

`PROJECT_SPEC.md` §6 and the plan require imported keyword text to be checked.
Today no function does this. A keyword is one row per project, with the origin of
its **first** arrival.

| Keyword origin | Proposed rule |
|----------------|---------------|
| `user_entered`, `rule_generated` | Derived from the user's own project fields; still link-scanned |
| `imported` | Sendable only if **every** recorded source that supplied it (the first import's source and each linked metric's source) passes the source rule. Any blocked or retracted one denies it |
| No recorded source | Denied |

Limit: a later file that contained the phrase but stored no number (only `<1`)
leaves no link, so it cannot be considered.

Project niche, audience and the research question are the user's own text under the
existing specification. They must still be link-scanned and shown in the
pre-send preview.

### 4.4 Other gaps

| Gap | Detail |
|-----|--------|
| No review state | A model's output has nowhere to wait for approval |
| No run type for AI work | See F5 |
| No record of what was sent | Required: exact evidence and keyword IDs and the payload |
| No money type | Costs need exact arithmetic: integer micro-dollars |
| Tests clear only `PR_*` variables | Provider keys and endpoint variables in a developer's shell would leak into tests |
| Forbidden-import list | It names `anthropic` and `openai` but **not `google` or `httpx2`** |

## 5. Conflicts between the proposal and the existing design

| # | Conflict | Proposed resolution |
|---|----------|---------------------|
| C1 | `PROJECT_SPEC.md` P7 and §6, and `ARCHITECTURE.md` §6, are written for Claude only | Generalise to every provider; one policy |
| C2 | `ARCHITECTURE.md` §6.2 says "enable server-side refusal fallbacks". That lets a provider answer with another model | **Remove.** It breaks "never silently switch models" |
| C3 | §6.1 lets the Anthropic SDK find credentials, including an `ant auth login` profile | Pass the key explicitly; never use ambient credential discovery |
| C4 | The offline test forbids `anthropic`, `openai`, `httpx` and `urllib` anywhere | **Needs your approval to edit a security test.** Allow each SDK only in its own adapter file; add `google` and `httpx2` to the forbidden list everywhere else. The rule becomes narrower per file and wider in what it forbids |
| C5 | F5: `research_runs.agent` allows three values; `keywords` and `keyword_ideas` must belong to such a run. The runner applies migrations in one transaction with foreign keys on, where SQLite's usual table rebuild (foreign keys off first) is unavailable | Do not rebuild. Record AI work in new request tables. `research_runs` keeps its current meaning |
| C6 | `keywords.origin` already reserves `llm_generated`, but a keyword is unique per project and later imports attach metrics to a matching phrase. A suggestion stored there would become "Supported by data" when the same phrase is imported, and would need a run type (C5) | Store suggestions in their own table. They are never keywords and cannot gain support. Adding one to `keywords` would be a later, explicit user action (decision D6) |
| C7 | Plan: web results enter as `pending review` evidence via `evidence_reviews`. Existing readers treat every unretracted evidence row as usable | Any future candidates go in staging tables. A source and evidence row are created only by a person's approval, through the existing services |
| C8 | The example configuration is YAML. There is no YAML parser, and `.gitignore` excludes every JSON file | Use TOML (`tomllib`, standard library) for configuration, model registry, prices and benchmark data. No new dependency or ignore exception |
| C9 | F3: a ledger inside each research database cannot enforce one combined budget (`--db` selects any file) | A separate ledger database per user (decision D4) |
| C10 | "Record actual cost": none of the three documentation sets showed a cost field in responses | Three labelled values: **estimated** (before the call), **computed from reported usage**, and **billed** (only from the provider's console; never claimed by the app) |
| C11 | The requested order builds adapters before budgets and security | Build the deny-by-default gate in the first code step. Keep real adapters unreachable until budget and policy steps pass |
| C12 | "Opportunity analysis" is a benchmark task and an example route; scoring is MS6 | Benchmark only, as written interpretation. No scores, weights, ranking or verdicts |
| C13 | LLM keyword or intent classification would overlap deterministic MS2 rules | Rules stay authoritative. Classification is a benchmark task only in MS3 |
| C14 | `DEVELOPMENT_PLAN.md` MS3 exit criteria cover one provider, review states and web search | Replace with the criteria in the implementation plan, after approval |

## 6. Proposed architecture

```text
 cli: llm, research, benchmark
      │
 services: llm admin · market research · benchmarks
      │             └── agents/market_research: facts and checks (no I/O)
      ▼
 llm/gateway.LLMGateway           the only exit
      1 route        task → configured provider and model; never a substitute
      2 select       load records by ID in one transaction
      3 policy       domain rules; any blocked item fails the whole request
      4 render       versioned prompt; third-party text delimited as data
      5 plan         worst-case cost; user approves this exact plan
      6 reserve      ledger, under its write lock, against the shared budget
      7 call         one adapter, one attempt, no database lock held
      8 normalise    model reported, usage, request ID, stop reason, errors
      9 validate     schema, then evidence IDs, claim types and numbers
     10 settle       ledger outcome; research records saved together
      │
 llm/providers: base · fake · anthropic · google · openai     (SDKs only here)
```

### Dependency rules (additions)

- `domain` stays pure: tasks, request and response models, money, policy, claim
  checks.
- `llm/providers/*` import `domain`, `llm` contract types and their own SDK. No
  database, no services.
- `llm/gateway` may use `db` repositories, as a service does.
- Only the registry imports adapters, and only the gateway uses the registry. A
  test enforces this.
- Services never import an SDK or an adapter.
- The gateway accepts **record IDs, a task and the user's question**, never raw
  third-party text.

Python cannot make bypass impossible; import tests plus a single construction path
make it a visible code change.

### Normalised contract

| Request | Response |
|---------|----------|
| task, provider, model, system text, user text, output schema, maximum output tokens, timeout | text or parsed object, model reported by provider, stop reason (`completed`, `refused`, `truncated`, `blocked`, `error`), usage (each field optional), request or response ID (optional) |

Errors are normalised to: authentication, permission, invalid request, rate limit,
overloaded, timeout, connection, provider error, refused, truncated, schema
invalid, model mismatch. Each says whether the request **may have been
processed**. Adapters raise `from None` so provider exception text, which can
repeat request data, does not travel.

**Capabilities** (structured output, search, token counting, usage fields) are
declared per model in the registry and checked before a call. Providers are not
treated as identical.

**Model mismatch.** If the response reports a different model from the one
requested, the result is recorded and rejected. Google documents automatic routing
of some retired model names to newer models, so this is not theoretical.

## 7. Provider capabilities and limitations

"Documented" means read on an official page. **None is verified by testing.** Some
facts came from parts of pages that the reading tool summarised (marked *s*).

| | Anthropic | Google (Gemini Developer API) | OpenAI |
|-|-----------|-------------------------------|--------|
| Official SDK | `anthropic` | `google-genai` (`google-generativeai` is deprecated) | `openai` |
| Structured output | `output_config.format`; `messages.parse` (*s*) | `response_mime_type` + schema, or the newer Interactions API | Responses API `text.format`; `responses.parse` |
| Schema limits | No length or numeric limits, among others (*s*) | Subset; **some constraints are silently ignored** | Strict: all fields required, no extra properties (*s*) |
| Consequence | **Always validate again locally with Pydantic** | same | same |
| Usage fields | input, output, cache read and write; thinking within output (*s*) | Names differ between its two APIs | input, output, reasoning; cached field name **not confirmed** |
| Request ID | `request-id` header | **Not found**; a response ID exists in one API | `x-request-id` header |
| Cost in response | None found | None found | None found |
| Idempotency key | None found | **Not checked** | None found |
| Token counting | Free; an **estimate** | Not billed; input only; not described as exact | Endpoint described as exact; price not stated |
| SDK retries by default | 2, including timeouts | **Not found**; confirm from the installed SDK | 2 |
| Default timeout | 10 minutes | **Not found** | 10 minutes (*s*) |
| Billing after a client timeout | Not found | **Not checked** | **Not checked** |
| Account spend limits | Not checked in this review | Prepay balance and tier caps; project cap marked experimental, with lag | Alerts, and optional hard limit that "is not instantaneous" |

**Ambient configuration that must be overridden or refused**

| Provider | The SDK can pick up |
|----------|---------------------|
| Anthropic | `ANTHROPIC_AUTH_TOKEN`, profiles under `~/.config/anthropic`, federation variables, `ANTHROPIC_BASE_URL`; `ANTHROPIC_LOG` enables SDK logging |
| Google | `GOOGLE_API_KEY` **takes precedence over** `GEMINI_API_KEY`; variables that switch to the enterprise (Vertex) service; proxy and certificate variables |
| OpenAI | `OPENAI_BASE_URL`, `OPENAI_LOG`; organisation and project variables not confirmed |

Adapters must pass the key and endpoint explicitly, set retries to zero, and
refuse to run while SDK debug logging is enabled.

**Data handling** (documentation statements, not legal advice; read the terms
yourself)

| Provider | Documented |
|----------|------------|
| Anthropic | API content is not retained by default, **except** "Covered Models" (the Fable and Mythos models: 30 days). Flagged content may be kept up to 2 years. Retained data is not used for training without permission; a general default-training statement was not found on the pages read |
| Google, **unpaid** | Content and responses are used to improve products, and **human reviewers may read them**. Google advises against submitting confidential information |
| Google, **paid** | Not used to improve products; logged for a limited time for abuse detection. "Paid" means a project with active billing. Terms require paid services for users in the EEA, Switzerland and the UK, age 18+, and business use |
| OpenAI | Not used for training unless you opt in; abuse-monitoring logs up to 30 days; Responses state is kept 30 days when stored. The default of `store` was not confirmed, so send `store=false` |

**The application cannot detect whether a Gemini key is on the paid tier.** It can
only require your recorded confirmation.

## 8. Web search (F4)

| | Anthropic web search | Google Search grounding | OpenAI web search |
|-|----------------------|-------------------------|-------------------|
| Documented price | $10 per 1,000, plus tokens | 5,000 requests a month free, then $14 per 1,000 | $10 per 1,000, plus tokens |
| Domain blocking | Block **or** allow list | No filter found | Allow and block lists, up to 100 each |
| Results reach the model before the app sees them¹ | Yes (an option filters them with model-written code first) | Yes | Yes |
| Display and storage | Citations must be shown to end users | Show with Search Suggestions. **No caching or analysis**; stored text only for listed purposes, up to 2 years | Inline citations must be prominent and clickable; storage rules not found |

¹ Follows from the search running inside the model request. Anthropic's pages say
so directly.

- With any model-integrated search, "marketplace content is never sent to a model"
  depends entirely on the search tool's filtering. The existing marketplace rule
  also matches Amazon and eBay country domains by pattern, which a domain block
  list cannot express completely.
- Google's grounding terms are incompatible with storing results for review and
  then analysing them, especially with another provider.

**Recommendation:** in MS3, define the provider-independent `SearchProvider`
interface and its approval rules, ship **no live search implementation**, and keep
adding sources by hand through the existing commands. Revisit with a specific
non-model search service whose terms allow review and storage, so that results can
be filtered **before** any model sees them. Choosing a model-integrated search
would mean accepting a risk that conflicts with non-negotiable rule 6.

## 9. Model selection and pricing

### Verification required before a model can be used

1. The exact identifier and "stable/GA" status on the provider's own page.
2. Not deprecated, or the retirement date recorded.
3. Prices, every tier, and any dated change, with URL and verification date.
4. Structured-output support and input/output limits.
5. Data-retention terms acceptable to you.
6. Availability to your account: **only an approved live call can show this**.

Registry entries carry `valid_from`, `valid_until`, `verified_on` and
`source_url`. A paid call is refused when no entry covers today or the entry is
older than a set age (proposed: 30 days).

### Candidates for benchmarking (standard tier, USD per million tokens)

These are **candidates, not defaults**. No quality has been measured.

| Provider | Model | Input | Output | Note |
|----------|-------|-------|--------|------|
| Anthropic | `claude-sonnet-5-5` | 2 | 10 | |
| Anthropic | `claude-haiku-5-5` | 0.10 | 0.50 | Higher rate above 100k prompt tokens |
| Anthropic | `claude-opus-5-5` | 4 | 20 | Named as default in `ARCHITECTURE.md` §6; that choice should be reopened |
| Google | `gemini-3.8-flash` | 0.75 → **1.50 from 2027-01-01** | 3.75 → **7.50** | |
| Google | `gemini-3.5-flash-lite` | 0.30 | 2.50 | |
| OpenAI | `gpt-6.2-sol` | 2 | 10 | Higher rate above 272k input |
| OpenAI | `gpt-6-luna` | 0.10 | 0.50 | Higher rate above 272k input |

No dated snapshot identifiers were found for the OpenAI models listed.

### Excluded or flagged on 2026-11-26

| Model | Reason |
|-------|--------|
| `gemini-2.5-pro`, `gemini-2.5-flash` | Documented shutdown 2026-12-01, **with automatic routing to other models** |
| `gemini-3.5-flash`, `gemini-3.7-flash` | Already routed to other models |
| `gemini-4-carbon`, `-neon`, `-argon` | No "stable" label found; Carbon and Argon prices **double on 2026-12-01** |
| `gemini-4-hydrogen` | Labelled stable ($1.50/$7.50); not shortlisted to keep the first comparison small |
| Gemini `-preview` and `-latest` names | Preview, or a moving alias |
| `claude-sonnet-4-5-20250929` | Retires 2026-11-30 |
| `claude-opus-4-5-20251101` | Deprecated; retires 2027-01-22 |
| Claude Fable and Mythos models | 30-day retention; some limited availability; higher price |
| `gpt-5`, `gpt-5-mini`, `gpt-5-nano`, `gpt-5-pro`, `o3`, `o3-pro` | Documented shutdown 2026-12-11 |
| `gpt-6.2-astra` | Not excluded, but $8/$40 limits a $20 budget |
| `gpt-6.1-terra` | Not excluded; $1/$5; add if wanted |

### What USD 20 buys

Worst case for one call with 8,000 input and 4,000 output tokens, from the listed
prices. This is arithmetic, not a usage forecast.

| Model | Per call | Calls in $20 |
|-------|----------|--------------|
| `claude-haiku-5-5`, `gpt-6-luna` | $0.0028 | 7,142 |
| `gemini-3.5-flash-lite` | $0.0124 | 1,612 |
| `gemini-3.8-flash` (2027 price) | $0.042 | 476 |
| `claude-sonnet-5-5`, `gpt-6.2-sol` | $0.056 | 357 |
| `claude-opus-5-5` | $0.112 | 178 |
| `gpt-6.2-astra` | $0.224 | 89 |

One benchmark pass of 30 cases: about **$4.62** worst case for the three mid-tier
candidates, or **$0.54** for the three low-cost ones. Repeats multiply this.

## 10. Database changes

Principles: migrations 0001–0004 unchanged; new tables only; append-only; no
provider keys; no change to existing rows. Column detail is in the plan.

| File | Database | Adds |
|------|----------|------|
| `ledger_migrations/0001_budget.sql` | **Ledger** (new file) | call reservations, attempt outcomes, budget overrides |
| `ledger_migrations/0002_benchmarks.sql` | Ledger | benchmark runs and results (synthetic only, kept away from research data) |
| `migrations/0005_llm_governance.sql` | Research | evidence grants and revocations; requests; exact evidence and keyword IDs sent |
| `migrations/0006_market_research.sql` | Research | summaries, claims, claim–evidence links, reviews, keyword suggestions |

**Not proposed:** tables for provider settings, the model registry, prices, prompt
versions or budget periods. Versioned files hold the registry and prompts; each
call stores the exact model, price entry and prompt hash it used. The budget
period is derived from each reservation's UTC month. No web-search tables.

The planned `llm_calls` and `evidence_reviews` tables in `DATABASE_SCHEMA.md` are
replaced by the above.

## 11. Security implications

| Risk | Control | Remaining risk |
|------|---------|----------------|
| Marketplace or unlicensed text is sent | F1/F2 fixes, per-record grant, scan of every transmitted string, preview before approval | Unlinked copied text; wrong user declaration |
| Retracted content is sent | Checked in the same transaction as the reservation | A retraction after sending cannot recall it; outputs become stale |
| Prompt injection in excerpts | Delimited as data; **no tools enabled**; output only parsed into a schema; nothing executed | A model can still be steered into a wrong interpretation |
| Fabricated facts or IDs | IDs must be among those sent; claim types; numbers must match cited records | **A real ID can be cited for something it does not say.** Human review is required |
| Output treated as data | Never written to sources or evidence; suggestions are not keywords | A person could retype it as evidence |
| Keys leak | Environment only, `SecretStr`, never stored, redaction tests, normalised errors, SDK logging refused | Process memory; third-party SDK defects |
| Key sent to the wrong place | Explicit key and fixed endpoint per adapter | A malicious proxy or certificate setting in the environment |
| Overspending | Reservation before every call, no automatic retry, approval | Estimates are not guarantees; provider billing may differ; use account limits too |
| Provider keeps or trains on data | Paid-tier confirmation, `store=false`, excluded retention-bound models | Provider terms and their changes |
| Dependency supply chain | Optional extras, locked versions, review of the added tree | New third-party code gains network access |
| Local copy of sent text | Stored only in your research database | The database becomes more sensitive |

## 12. Testing strategy

Offline, deterministic, with fakes. Details are in the plan. Two limits to state
now: mocked adapter tests prove the code against **our reading** of the APIs, and
fake-model tests prove the checks, **not model quality**. Only separately approved
live smoke tests and benchmarks can show either.

## 13. Backward compatibility

- Every existing command keeps its behaviour. New features are new command groups.
- With no SDK installed and no key set, everything from MS1 and MS2 works.
- Research databases upgrade through 0005 and 0006; no existing row changes. After
  upgrading, older code refuses the database, as before: back up first.
- **Intended behaviour change (F1):** some sources currently sendable will become
  blocked. Nothing sends today, so no past result is affected.
- Existing tests must change only where they list migrations
  (`test_database_guards_m2.py:399`, `test_m2_compatibility.py:96,104`,
  `test_sample_policy.py:827–838`), and the import rule (C4).
  `test_keyword_rules.py` keeps rejecting `llm_generated` keywords and ideas.

## 14. Risks and mitigations

| Risk | Mitigation |
|------|------------|
| Model names, prices and terms change quickly (several change within weeks) | Dated registry entries; stale entries block calls; re-verify before each live step |
| Three SDKs, three behaviours | One contract, capability checks, per-adapter tests, add one provider at a time if preferred |
| Citation checks give false confidence | Label what is checked; require review; never present summaries as evidence |
| Too little permitted data to summarise | Report "insufficient evidence" without calling a model |
| Scope is large | Stop for approval after every step; web search deferred |
| Benchmark too small to rank models | Report per-case results and sample size; no automatic winner |
| Added dependencies weaken offline use | Optional extras and lazy imports |

## 15. What this review did not do

No code, test, migration or existing document was changed. No API was called. No
SDK was installed or inspected. Platform terms of marketplaces were not reviewed.
Provider terms were only read in the parts quoted above. Anthropic account spend
limits and several Google SDK settings were not established.

## Sources

Anthropic: [models](https://platform.claude.com/docs/en/about-claude/models/overview) ·
[pricing](https://platform.claude.com/docs/en/about-claude/pricing) ·
[deprecations](https://platform.claude.com/docs/en/about-claude/model-deprecations) ·
[structured outputs](https://platform.claude.com/docs/en/build-with-claude/structured-outputs) ·
[web search](https://platform.claude.com/docs/en/agents-and-tools/tool-use/web-search-tool) ·
[errors](https://platform.claude.com/docs/en/api/errors) ·
[token counting](https://platform.claude.com/docs/en/build-with-claude/token-counting) ·
[data retention](https://platform.claude.com/docs/en/manage-claude/api-and-data-retention) ·
[Python SDK](https://platform.claude.com/docs/en/api/sdks/python) ·
[credential order](https://platform.claude.com/docs/en/manage-claude/wif-reference)

Google (the `ai.google.dev/gemini-api` addresses redirected to these):
[models](https://aistudio.google.com/docs/models) ·
[pricing](https://aistudio.google.com/docs/pricing) ·
[deprecations](https://aistudio.google.com/docs/deprecations) ·
[structured output](https://aistudio.google.com/docs/structured-output) ·
[search grounding](https://aistudio.google.com/docs/google-search) ·
[terms](https://aistudio.google.com/docs/terms) ·
[API keys](https://aistudio.google.com/docs/api-key) ·
[billing](https://aistudio.google.com/docs/billing) ·
[Python SDK](https://github.com/googleapis/python-genai)

OpenAI: [models](https://developers.openai.com/api/docs/models) ·
[pricing](https://developers.openai.com/api/docs/pricing) ·
[deprecations](https://developers.openai.com/api/docs/deprecations) ·
[structured outputs](https://developers.openai.com/api/docs/guides/structured-outputs) ·
[web search](https://developers.openai.com/api/docs/guides/tools-web-search) ·
[data controls](https://developers.openai.com/api/docs/guides/your-data) ·
[token counting](https://developers.openai.com/api/docs/guides/token-counting) ·
[spend limits](https://developers.openai.com/api/docs/guides/spend-limits) ·
[Python SDK](https://github.com/openai/openai-python)
