# Architecture

## 1. Shape of the system

A single local Python application backed by one SQLite file. There are no
services to deploy and no queues.

```
 ┌──────────────┐   ┌────────────────────┐
 │ CLI (MS1)    │   │ Streamlit (MS8)    │      interfaces: no business logic
 └──────┬───────┘   └─────────┬──────────┘
        └──────────┬──────────┘
          ┌────────▼─────────┐
          │ services         │                 use cases, transaction boundaries
          └───┬──────────┬───┘
              │          │
   ┌──────────▼───┐   ┌──▼───────────────┐
   │ agents       │   │ db               │     agents: research logic (MS2+)
   │ (MS2–MS7)    │   │ repositories     │     db: all SQL lives here
   └──┬───────────┘   └──┬───────────────┘
      │                  │
   ┌──▼──────────────────▼──┐
   │ domain                 │                  Pydantic models and pure rules
   └────────────────────────┘

   providers/  (MS2+)  file importers and optional external data adapters
   llm/        (MS3+)  the gateway: the only way to a model provider
```

## 2. Dependency rules

- `domain` imports nothing else from the application and does no I/O.
- `db` imports `domain`. SQL appears nowhere else.
- `services` imports `domain`, `db`, `agents` and `providers`, and owns
  transactions.
- `providers` turn files (later, external responses) into validated domain
  objects. They import only `domain` and never touch the database.
- `agents` receive validated domain objects and return result objects. They do not
  open database connections; a service saves what they return. This keeps them
  testable without a database.
- `cli` and `dashboard` call `services` only.
- `llm` imports `domain`, `db` and `services`. Nothing else imports `llm` yet.
- Only `llm.gateway` uses the provider registry or calls an adapter. Adapters
  import only the `domain.llm` contract and each other. Tests check all of this.
- No provider library is installed or imported. A later step must narrow, and get
  approval for, the test that forbids them.

A test checks the import directions, that SQL is run only in `db`, and that no
network or LLM library is imported.

## 3. What "agent" means here

The six "agents" are modules with a narrow, typed job. In the MVP they are
**deterministic pipelines**. Some may ask Claude for one bounded step. None of
them chooses its own actions in a loop. This is cheaper, repeatable and testable.
More autonomy is a post-MVP decision.

| Agent | Input | Output | Works offline | Optional Claude step |
|-------|-------|--------|---------------|----------------------|
| Keyword research | project fields and the user's keywords | labelled suggestions and ideas | Yes (templates, modifiers, seasonal calendar) | Extra suggestions, always `llm_generated` |
| Market demand | sources, evidence, Trends CSV | demand summary with citations | Yes | Web search for candidate sources, held for review |
| Competitor analysis | competitor records | comparison and price ranges | Yes | Positioning summary of permitted text |
| Customer research | feedback records | themes with counts and IDs | Yes (tagging) | Theme assistance on permitted text |
| Niche scoring | all of the above | score snapshot | Yes | None. Scores are calculated by code only. |
| Report generation | stored results | report model → MD/XLSX/PDF | Yes | Wording of the summary, from cited facts only |

## 4. Package layout

Built in MS1 and MS2 unless marked.

```
src/publishing_research/
├── config.py            environment-based settings
├── logging_setup.py     logging configuration
├── errors.py            application exception types, row errors
├── domain/
│   ├── enums.py
│   ├── base.py          shared model settings and field checks
│   ├── project.py       research project models
│   ├── evidence.py      source and evidence models
│   ├── keyword.py       keywords, ideas and support derivation
│   ├── metrics.py       what is a valid keyword measurement
│   ├── provenance.py    data fingerprints, sample figures, metric-type wording
│   ├── audit.py         rules for reviewing stored records
│   ├── retraction.py    retractions and records with their standing
│   ├── imports.py       import inputs and summaries
│   ├── run.py           research runs
│   ├── marketplace.py   every rule for recognising marketplace links and names
│   ├── llm.py           provider request, response, preview and approval contracts
│   ├── llm_payload.py   the exact form in which records are sent
│   ├── llm_requests.py  request lifecycle and retention rules
│   ├── money.py         integer micro-dollars, price entries, worst-case cost
│   └── llm_policy.py    may this source, evidence or keyword go to an LLM?
├── db/
│   ├── database.py      connections and transactions
│   ├── migrator.py      ordered, checksummed migrations
│   ├── migrations/      0001_foundation, 0002_keyword_research, 0003_import_provenance,
│   │                    0004_sample_history_override, 0005_llm_governance,
│   │                    0006_llm_source_revocation, 0007_llm_retention_and_lifecycle
│   ├── snapshot.py      copy a database's files without opening it
│   ├── audit.py         read an audit copy of any schema version
│   └── repositories/    projects, evidence, keywords, runs, imports, retractions, llm
├── agents/keywords/     generator.py, intent.py, seasonal.py (more in MS3–MS7)
├── providers/           csv_table.py, keyword_metrics.py, google_trends.py, trends_check.py
├── services/            projects, evidence, keywords, imports, samples, llm_permissions
├── cli/                 one module per command group
├── llm/                 gateway, policy, prompts, registry, config, secrets, budget,
│   │                    execution_log
│   └── providers/       base (contract) and fake; real adapters are not built
└── dashboard/           (MS8)
```

Packages are created when they get real code. There are no empty placeholders.

## 5. Evidence and provenance

```
research_project ─< source ─< evidence ─< (links from keyword metrics,
                                           competitors, scores, report claims)
```

- A **source** says where something came from: type, title, URL or reference,
  publisher, collection date, country, collection method, LLM permission,
  marketplace flag and synthetic flag.
- **Evidence** says what it showed: a supporting excerpt and optionally a
  measurement (name, value and unit together), a time period, a country and a
  classification.
- Sources and evidence are **append-only**. A database trigger rejects updates and
  deletes, so a citation in an old report keeps its meaning. Keywords, metric
  links, ideas, import batches and retractions are append-only too. A research run
  can only be changed once, to finish it.
- A **retraction** withdraws a source or one evidence record, with a reason and
  time. Nothing is edited. Retracting a source withdraws its evidence by
  derivation; no rows are copied. Code that cares about standing must use
  `SourceRecord` and `EvidenceRecord` (`list_source_records`,
  `list_evidence_records`). The plain `list_sources` and `list_evidence` return the
  full history, retracted records included.
- A **keyword's support status** is computed by one function,
  `domain.keyword.derive_support_status`, from its metrics and their retractions.
  No status is stored.
- Assumptions (MS6) live in their own table, so they cannot be mistaken for
  evidence.

The key rules are enforced twice: in Pydantic for clear error messages, and by
SQLite constraints and triggers for code paths that skip a model.

**Limit of this guarantee:** it ensures a claim *has* a recorded source. It cannot
prove that the source is accurate or that someone transcribed it correctly. That
needs human review. Anyone with direct access to the database file can also remove
the triggers.

### CSV import flow

```
read bytes (size limit) → checksum → project, marker and identical-file checks
  → validate source details → metric-type wording → parse and validate every row
  → fingerprint the parsed data → synthetic and same-data checks   (no writes yet)
  → one write transaction: repeat the database checks → run with provenance,
    source, keywords, evidence, metric links, batch → commit, or roll back all
```

Fingerprints are computed before the write lock is taken. Two are kept:
`figures` (metric type, keyword, country, period, value) guards against synthetic
data, so relabelling cannot evade it; `content` adds classification and method note
and detects duplicates, so a changed label still counts as a change. For batches
saved before fingerprints existed, both are recalculated from stored evidence when
needed and never written back. `import trends-check` runs the parser without a
database.

Pandas reads every cell as text, so it never guesses types. The standard `csv`
module first checks that each row has the right number of fields, because Pandas
pads short rows without saying so.

## 6. Model integration

Step 3.1 of Milestone 3 built the provider-independent foundation. No real
provider exists. Current design and limits:
`docs/milestones/MS3_STEP_3_1_COMPLETION_REPORT.md`.

### 6.1 Gateway

`llm.gateway.LLMGateway` is the single exit point. It:

1. accepts **record IDs, a task and the user's question**, never raw third-party
   text;
2. applies every permission rule to the whole request; one refused item refuses
   all of it;
3. builds the exact request and a worst-case cost, and requires a matching,
   single-use approval;
4. records the approval, and checks every permission again in the write
   transaction that marks the request `transmitting` (the point of no return),
   then calls once, with no retry and no substitute. Nothing is sent unless the
   database holds the record, and **no real provider can be called in this version**;
5. validates the result and returns a normalised response or a typed error.

The rest of this section is the **earlier design for Claude only**, written before
Milestone 3. It is kept until the provider step replaces it. Where it differs from
the above or from the Milestone 3 plan, they apply. In particular, **refusal
fallbacks and ambient credential discovery must not be used**.

### 6.2 Request conventions

Confirm these against current API documentation when MS3 starts.

- Model comes from `PR_LLM_MODEL`, default `claude-opus-5-5`. Set `effort`
  explicitly per task.
- Structured output: `client.messages.parse()` with a Pydantic output model.
  Schema validity does not make content true, so extracted values are checked
  against the supplied evidence.
- Do not send `temperature`, `top_p`, `top_k`, `budget_tokens` or a forced
  `tool_choice`; current models reject them.
- Check `stop_reason` before reading content, and handle `refusal`, `max_tokens`
  and `pause_turn`. Do **not** enable refusal fallbacks: no other model may answer.
- Treat all source text as untrusted data: it is delimited, and instructions found
  inside it are not followed.

### 6.3 Web search: two separate steps

API citations cannot be combined with structured output, so one request cannot do
both.

1. **Discover:** call with `web_search_20260209`, a `max_uses` cap, `user_location`
   set to the target country and `blocked_domains` set to recognised marketplaces.
   Code reads URLs and cited text **from the API's result and citation blocks**,
   not from the model's prose. A tool error arrives inside a successful HTTP
   response and must be checked for.
2. **Review:** candidates are stored as `pending review`. Only text quoted by a
   citation block may become an excerpt. A model's summary never becomes evidence.
   A person approves each item, preferably after opening the link.

Any later structured extraction is a separate request over approved text.

### 6.4 Cost

Prices checked on 2026-11-26 on the
[Claude pricing page](https://platform.claude.com/docs/en/about-claude/pricing).
They can change.

| Item | Price (USD) |
|------|-------------|
| `claude-opus-5-5` (default) | $4 input / $20 output per million tokens |
| `claude-sonnet-5-5` | $2 / $10 |
| `claude-haiku-5-5` (prompts up to 100k tokens) | $0.10 / $0.50 |
| Web search | $10 per 1,000 searches, plus tokens for the results |
| Batch API | 50% off token prices |

Choosing a cheaper model is a quality trade-off for the owner to make. Compare
output on sample tasks first. Other controls: LLM features off by default,
`max_uses` on search, budget caps, a response cache keyed by a hash of the input,
and the Batch API for work that can wait.

## 7. Cross-cutting concerns

**Configuration.** `pydantic-settings`, prefix `PR_`, optional `.env`. Settings
are added only when code reads them. `.env` is git-ignored.

**Errors.** Every expected failure derives from `ResearchAssistantError`
(`NotFoundError`, `DuplicateError`, `InputError`, `ImportRejectedError` with row
errors, `DatabaseError`, `MigrationError`, `ConfigurationError`). The CLI turns these and Pydantic
`ValidationError` into short messages with a non-zero exit code. Unexpected errors
are logged with a traceback. Control characters are removed from error output,
because errors can repeat text from an imported file.

**Logging.** Standard library, to stderr, with an optional rotating file. Log IDs
and counts, never keys, feedback text or excerpts.

**Database.** `sqlite3` without an ORM. Foreign keys on, WAL mode, busy timeout,
`STRICT` tables (SQLite 3.37 or later). One connection per unit of work, which
suits Streamlit's threads. Writes start with `BEGIN IMMEDIATE`.

**Security.** Parameterised SQL only. URLs must be http(s) without embedded
credentials. Imports have size and row limits. From MS7, Excel export must neutralise cells starting with `=`, `+`,
`-` or `@` to prevent formula injection, and the dashboard must not render
imported text as raw HTML. The dashboard binds to localhost.

## 8. Decisions

| Decision | Reason | Revisit when |
|----------|--------|--------------|
| `sqlite3`, hand-written SQL | Small schema; constraints and triggers stay visible; fewer dependencies | Moving to a server database |
| `argparse` CLI, one module per command group | Usable and testable with no extra dependency | The dashboard may replace most use |
| Pandas for CSV, all cells as text | Required parser; type guessing could alter figures silently | — |
| Row-by-row inserts in imports | Every row passes the same models and triggers as manual entry | Large imports become a real workload |
| `pycountry` for ISO codes | Avoids a hand-copied code list | — |
| Provenance in the run's JSON, with trigger-only migration 0003 | Runs are already immutable; no table changes or backfill | Provenance must be queried at scale |
| Same-data override needs a written reason | Independent sources can report equal figures | — |
| Identified synthetic data has no override; plain sample-project history does, with a reason | Real data tried in a sample project must be recoverable; known synthetic data must never become real | Overrides prove to be misused |
| Overrides are recorded in a table as well as in the run record | One row per matched import, with both IDs; the database requires the rows before a run completes | — |
| Unrecognised sample imports need confirmation or a synthetic declaration | The permanent effect is explained before anything is written | — |
| Everything in a sample project keeps the sample-data flag | It contains the data; the record says separately whether it was identified as synthetic | — |
| The audit reads a file copy and only reports | The original is never opened by SQLite; judging a record is a person's job | — |
| `.gitignore` excludes data file types, with exceptions listed by name | Private exports have unpredictable names | A project needs many data files |
| `Time` layout limited to what one export showed (weekly, no preamble) | Its headings carry no Trends signature, so looser rules would accept ambiguous files | Another real export is validated |
| File names never supply geography; the observed Worldwide name only refuses a contradiction | Names can be changed, so they are not evidence | — |
| No mandatory "this is real data" flag | It would be typed from habit and verifies nothing; automatic checks and a recorded synthetic flag are used instead | Real synthetic data reaches a real project |
| Dependencies added per milestone | Pandas, OpenPyXL, Streamlit, Anthropic and a PDF library arrive with the code that uses them | — |
| PDF library chosen in MS7 | It must handle the project's languages; non-Latin text needs suitable fonts | MS7 |
| Deterministic agents | Cost, repeatability, testability | After the MVP |
