# Database Schema

SQLite, one file (default `data/research.db`, set by `PR_DATABASE_PATH`).

## Conventions

- `STRICT` tables; foreign keys enabled on every connection
- Integer surrogate keys
- Timestamps: UTC ISO 8601 text. Dates: `YYYY-MM-DD` text
- Booleans: `INTEGER` limited to 0 or 1
- Enumerations: `TEXT` with `CHECK` constraints, matching `domain/enums.py`
  (a test compares the two)
- `ON DELETE RESTRICT` everywhere; research history is not cascaded away

## Migrations

Files `db/migrations/NNNN_name.sql`, numbered from 1 without gaps. The runner:

1. takes a write lock with `BEGIN IMMEDIATE`;
2. compares the applied versions and their SHA-256 checksums with the files;
3. stops if an applied file changed or the database is newer than the code;
4. applies all pending files and commits them together, or none.

Migration files must not contain their own `BEGIN` or `COMMIT`. Back up the
database file before upgrading. There are no down-migrations.

## Part 1: Implemented in migration 0001 (Milestone 1)

The migration file is the authoritative definition. This is its summary.

```
research_projects 1──* project_seed_keywords
research_projects 1──* sources 1──* evidence
```

### `schema_migrations` (created by the runner)

`version` PK, `name`, `checksum`, `applied_at`.

### `research_projects`

| Column | Type | Rules |
|--------|------|-------|
| id | INTEGER | PK |
| name | TEXT | required, unique `NOCASE`, 1–120 |
| category | TEXT | enum |
| niche | TEXT | 1–200 |
| target_audience | TEXT | 1–500 |
| target_country | TEXT | 2 uppercase letters |
| language | TEXT | required |
| product_format | TEXT | enum |
| status | TEXT | `active` (default) or `archived` |
| is_sample | INTEGER | 0 or 1; cannot change after creation (trigger) |
| created_at, updated_at | TEXT | required |

Projects cannot be deleted (trigger).

### `project_seed_keywords`

The keywords the **user typed** when creating a project. They are inputs, not
research findings.

| Column | Type | Rules |
|--------|------|-------|
| id | INTEGER | PK |
| project_id | INTEGER | FK |
| position | INTEGER | 0 or more; unique per project |
| keyword | TEXT | 1–100; unique per project, `NOCASE` |

The application removes duplicates with Unicode case folding. SQLite's `NOCASE`
only folds ASCII, so it is a backstop.

### `sources`

| Column | Type | Rules |
|--------|------|-------|
| id | INTEGER | PK |
| project_id | INTEGER | FK |
| source_type | TEXT | `web_page`, `public_report`, `google_trends_export`, `data_provider`, `authorised_api`, `user_observation`, `survey`, `customer_feedback` |
| title | TEXT | 1–300 |
| url | TEXT | nullable; http(s). **Required** for `web_page` |
| reference | TEXT | nullable; file name, licence, or how observed |
| publisher | TEXT | nullable |
| collected_on | TEXT | required valid date |
| country | TEXT | 2 uppercase letters (`WW` = worldwide) |
| collection_method | TEXT | `manual_entry`, `file_import`, `api`, `llm_web_search`, `sample_data` |
| llm_use_permission | TEXT | `unknown` (default), `allowed`, `prohibited` |
| llm_permission_basis | TEXT | required when `allowed` |
| is_marketplace_content | INTEGER | cannot be 1 together with `allowed` |
| is_synthetic | INTEGER | 1 only in sample projects (trigger), and exactly when `collection_method` is `sample_data` |
| created_at | TEXT | required |

At least one of `url` and `reference` must be present. Rows are immutable
(triggers block `UPDATE` and `DELETE`).

Future dates are rejected by the model, not the database, because a `CHECK`
cannot safely depend on the current time. Marketplace link detection and URL
syntax checks are also in the model only.

### `evidence`

| Column | Type | Rules |
|--------|------|-------|
| id | INTEGER | PK |
| source_id | INTEGER | **NOT NULL** FK |
| classification | TEXT | `observed`, `reported`, `estimate` |
| excerpt | TEXT | required, 1–4000: what supports the record |
| metric_name | TEXT | nullable |
| metric_value | REAL | nullable, finite |
| metric_unit | TEXT | nullable |
| method_note | TEXT | required when `estimate` |
| country | TEXT | required; defaults to the source's country |
| period_start, period_end | TEXT | nullable dates; end not before start |
| created_at | TEXT | required |

The three metric columns are all present or all null. Rows are immutable.

A project's evidence is found through `sources.project_id`. Storing the project ID
only once means evidence cannot point at one project and its source at another.

## Part 2: Implemented in migration 0002 (Milestone 2)

The migration file is the authoritative definition. This is its summary.

```
research_projects 1──* research_runs 1──* keywords 1──* keyword_metrics *──1 evidence
                                     1──* keyword_ideas
research_runs 1──1 import_batches 1──1 sources
retractions *──1 sources  or  evidence
```

No table has a support-status column.

### `research_runs`

| Column | Rules |
|--------|-------|
| id, project_id | FK to project |
| agent | `keyword_research`, `keyword_metrics_import`, `google_trends_import` |
| parameters | JSON: rules version and project inputs, or file name and checksum |
| status | `running`, `completed`, `failed` |
| started_at, finished_at | `finished_at` is null exactly while running |

A run can be updated once, from `running` to finished, and nothing else about it
may change. It cannot be deleted. Work and run are saved in one transaction, so
failed work leaves no run. MS2 never writes `failed`.

### `import_batches`

`project_id`, `run_id` (unique), `source_id` (unique), `import_type`
(`keyword_metrics`, `google_trends`), `file_name`, `checksum` (64 lower-case hex),
`data_rows`, `evidence_created`, `keywords_created`, `values_skipped`,
`imported_at`.

The run and source must belong to the batch's project, and the run must be a
running one of the matching kind. A trigger rejects a checksum already imported
into the project **unless that earlier source is retracted**, which is why this is
not a plain unique constraint. Another project may import the same file.

### `retractions`

`source_id` or `evidence_id` (exactly one; each unique), `reason` (required, up to
1,000 characters), `retracted_at`. A project is found through the target.

### `keywords`

| Column | Rules |
|--------|-------|
| id, project_id, run_id | the run that first added it |
| text | 1–100 |
| normalized_text | case-folded, set by the application; unique per project |
| tier | `primary`, `secondary`, `long_tail`; null only if `origin` is `imported` |
| intent | `informational`, `commercial`, `transactional`, `navigational`, `unclassified` |
| intent_signal | the word that triggered the rule |
| origin | `user_entered`, `rule_generated`, `llm_generated` (reserved), `imported` |
| created_at | required |

The application, not the database, refuses new `llm_generated` keywords, so MS3
can allow them without rebuilding the table.

`project_seed_keywords` (0001) still holds exactly what the user typed. Those
words are also copied into `keywords` with origin `user_entered` the first time
research or an import runs, so that Milestone 1 projects work too.

### `keyword_metrics`

`keyword_id`, `evidence_id` (**NOT NULL, unique**: one measurement supports one
keyword), `metric_kind` (`search_volume`, `relative_interest`), `created_at`. The
figures stay in `evidence`, so there is one copy.

On insert, a trigger requires:

- the evidence's source to be in the keyword's project
- the evidence's metric name to equal `metric_kind`, with the matching unit and
  value range
- `search_volume`: a whole number of 0 or more, from a source type that can report
  it, with no Google Trends link
- `relative_interest`: 0–100, from a `google_trends_export` source
- neither the evidence nor its source to be retracted

A later retraction keeps the link; the derivation then ignores it.

### `keyword_ideas`

`project_id`, `run_id`, `idea_type` (`related_product`,
`seasonal_opportunity`), `title`, `normalized_title` (unique per project and
type), `rationale`, `origin` (`rule_generated`, `llm_generated`), `occasion`,
`months` (such as `3,4`), `country`, `created_at`. `occasion`, `months` and
`country` are all set for seasonal ideas and all null otherwise. Ideas hold no
figures.

### Rules added to tables from migration 0001

These are new triggers; they apply to new rows only.

- Evidence cannot be added to a retracted source.
- On a Google Trends source (by type, or a `trends.google.` link in its URL or
  reference), a metric must be `relative_interest`, `index_0_100`, 0–100.

### Isolation and history

Keywords and ideas can be added only to a running run of their own project. All
five record tables (`keywords`, `keyword_metrics`, `keyword_ideas`,
`import_batches`, `retractions`) reject updates and deletes, including through
`INSERT OR REPLACE`.

### Changes from the Milestone 1 plan

`keywords` gained `normalized_text` and `intent_signal`; `keyword_ideas` gained
the seasonal fields; `import_batches` gained links to project, run and source; and
duplicate detection became a trigger so a retracted import can be redone.

## Part 3: Implemented in migration 0003 (MS2 hardening)

**Triggers only.** No table, column, index or row is added or changed. The
migration file is the authoritative definition.

### Why a migration

The application checks these rules first. A database backstop needs triggers, and
released migrations 0001 and 0002 are never edited.

### Compatibility

- Existing rows are neither rewritten nor re-judged; every rule fires on insert.
- Databases created by the M1 and M2 code upgrade with `init-db`.
- Older code refuses an upgraded database as "newer than this version". There is no
  down-migration: back up first.

### Provenance in `research_runs.parameters` (import runs)

Alongside `file_name`, `checksum` and `country`:

| Key | Meaning |
|-----|---------|
| `provenance_version`, `fingerprint_version` | 1 |
| `metric_type` | `search_volume` or `relative_interest` |
| `source_type` | the source's type |
| `synthetic`, `synthetic_reasons` | flag, and `sample_project`, `file_marker`, `shipped_sample_content` |
| `content_fingerprint`, `figures_fingerprint` | SHA-256 of the parsed data, with and without labels |
| `same_content_as` | batches that held the same data; usually an empty list |
| `same_content_reason` | present only when the user imported the same data on purpose |

Runs saved by M2 lack these keys. Migration 0002 already stops runs being rewritten.

### Triggers

| Trigger | Refuses |
|---------|---------|
| `import_batches_need_provenance` | a batch for a `file_import` or `sample_data` source whose run lacks versions or fingerprints |
| `import_batches_provenance_matches` | recorded metric type, source type or synthetic flag that contradict the batch and source; a source type that cannot report the metric |
| `import_batches_no_synthetic_figures_in_real_project` | shipped sample figures, or figures recorded in any sample project, in a real project. **Dropped by migration 0004** |
| `import_batches_no_duplicate_content` | the same content fingerprint as an unretracted batch of the project, without a reason |
| `evidence_search_volume_does_not_name_google_trends` | `search_volume` evidence whose source text or method note names Google Trends |

The list of shipped sample fingerprints appears in the migration and in
`domain/provenance.py`; a test compares both with the sample files. If a sample
file changes, a new migration and a new Python entry are needed. If fingerprint
rules change, a new version and a new migration are needed.

**Limits.** The triggers compare what the application records and cannot recompute
fingerprints, so false values defeat them. The provenance requirement applies to
sources whose collection method says they are imported files. Batches saved without
fingerprints are compared only by the application. The wording check in SQLite
folds ASCII only and is narrower than the Python check.

## Part 4: Implemented in migration 0004 (sample-history override)

### Why a migration

The 0003 trigger refused every figure found in sample-project history, so no
override was possible. Released and earlier migration files are not edited; 0004
**drops that one trigger**, then adds narrower rules and an audit table.

### Compatibility

- No existing table, column or row changes. All other triggers are unchanged. New
  rules apply to new rows.
- Databases at schema 1, 2 or 3 upgrade with `init-db`. Older code refuses an
  upgraded database; there is no down-migration, so **back up first**.
- Figures that 0003 blocked only as history can now be imported with an override.
  Runs saved by 0003-era code keep their recorded reasons: marked or shipped data
  stays blocked.

### `sample_history_overrides`

| Column | Rules |
|--------|-------|
| id | PK |
| import_batch_id | FK: the real-project import being made |
| matched_batch_id | FK: an earlier sample-project import with the same figures; unique together with the above |
| reason | non-blank, up to 500 characters |
| recorded_at | required |

Append-only. The reason and all matched IDs are also in the import's immutable run
record (`history_override_reason`, `history_override_matches`). Runs also record
`sample_history_confirmed` and the `synthetic_reasons` values
`declared_synthetic` and `identified_earlier`.

### Triggers

| Trigger | Refuses |
|---------|---------|
| `import_batches_no_identified_synthetic_in_real_project` | in a real project, **whatever override is claimed**: shipped figures; an identifying reason on the run itself; figures a sample-project run identifies as synthetic |
| `import_batches_sample_history_needs_override` | sample-history figures without a reason that names every matching sample batch |
| `import_batches_history_override_is_applicable` | an override on a sample project, without a reason, or naming batches that are not matching sample imports |
| `sample_history_overrides_match_the_import` | an audit row that differs from its unfinished import's record |
| `research_runs_override_audit_is_complete` | completing a run while any audit row is missing |
| `sample_history_overrides_no_update`, `_no_delete` | changing or removing audit rows |

**Limits.** As in 0003, the rules rely on what the application records. Batches
without stored fingerprints are matched only by the application; the database
accepts them as named matches.

## Part 5: Implemented in migration 0005 (LLM permission and request record)

Added by Milestone 3, step 3.1. It adds six `STRICT` tables and their triggers.
**No existing table, trigger, column or row is changed.** Every existing evidence
record starts without permission to be sent. As with any upgrade, older code
refuses the database afterwards: back up first. There are no columns for keys.

| Table | Purpose and key columns |
|-------|-------------------------|
| `llm_evidence_grants` | evidence, SHA-256 of the exact text shown, basis, time. At most one unrevoked grant per record |
| `llm_grant_revocations` | grant (once), reason, time |
| `llm_requests` | project, **unique** plan ID, task, provider, provider kind, model, prompt ID, version and hash, **exact content sent** and its hash, price entry, estimate |
| `llm_request_evidence` | request, evidence, grant, text hash |
| `llm_request_keywords` | request, keyword |
| `llm_request_outcomes` | one per request: status, error kind, may have been processed, stop reason, model and request ID reported, token counts (**NULL if not reported**), cost computed from them, response hash (**not the text**), latency |

A request is recorded **before** it is sent. One without an outcome was
interrupted and may have been sent.

**Triggers:** all six tables are append-only. A grant needs active evidence of an
active project and an unretracted source that is `allowed` and not marked as
marketplace content. A request cannot be recorded for an archived project, or for
an external provider in a sample project. Linked evidence needs a live grant for
that record and text, in the same project, with nothing retracted. Linked keywords
need every supplying source to be permitted. Nothing can be added after the
outcome. The database **cannot** judge what a text says, apply the marketplace
name rules, or check that a hash matches its text; the application does that.

## Part 6: Implemented in migration 0006 (revoking a source's LLM permission)

Added by the step 3.1 hardening. One table and five triggers; **no existing table,
trigger, column or row is changed.**

**Why a migration:** sources are append-only, so their permission cannot be edited.
Revoking every evidence grant did not stop a source's keywords from being sent, and
retracting a source also withdraws its figures from other research.

| Table | Purpose and key columns |
|-------|-------------------------|
| `llm_source_revocations` | source (**once**), reason, time |

**Triggers:** append-only; a revoked source cannot receive an evidence grant, and
its evidence and keywords (from the importing source or any measurement) cannot be
recorded in a request. These add to the triggers of 0005. The marketplace name
rules remain in the application only.

## Part 7: Implemented in migration 0007 (retention and request lifecycle)

Added by step 3.1.1. **It moves the stored request text:** `llm_requests.content` is
copied into `llm_request_content`, the copy is checked row by row (any difference
aborts the whole upgrade), and then the old column is dropped. No row is deleted and
no source, evidence, keyword or project table changes. Back up first.

| Table | Purpose and key columns |
|-------|-------------------------|
| `llm_request_content` | request, exact text. The **only** deletable record |
| `llm_request_retention` | request, created at, expires at (checked: 90 days later) |
| `llm_request_events` | lifecycle history: request, state, detail, time |
| `llm_deletion_batches` | cause (`retention`, `explicit`), reason, selection, time |
| `llm_content_deletions` | request (once), batch, time |
| `llm_deletion_cleanups` | batch, time the files were cleaned. Missing means pending |

For requests recorded before 0007, events are filled in from their outcomes. One
without an outcome is left `transmitting`: it may have been sent.

**Triggers:** content is written once before approval, never edited, never put back,
and deleted only with a deletion record. Only finished requests can have text
deleted, and a `retention` deletion only after expiry. States follow the lifecycle;
an end state needs the matching outcome, and an outcome needs `transmitting`. **A
request can become `transmitting` only if its project, grants, evidence, sources and
keyword provenance are all still permitted.** Records cannot be added to a request
after approval. All history tables are append-only. The marketplace **text** rules
remain in the application only.

## Part 8: Planned (not yet created)

Each design is provisional until its milestone. Later tables that cite evidence
must also check that the evidence belongs to the same project.

| MS | Table | Purpose and key columns |
|----|-------|-------------------------|
| 3 | research summary, claim, review and suggestion tables | see `docs/milestones/MS3_IMPLEMENTATION_PLAN.md` (migration 0008 or later; the earlier `evidence_reviews` design is replaced) |
| 4 | `competitors` | project, **source_id NOT NULL**, product name, price in minor units with currency, observed date, format, audience, positioning, differentiation |
| 4 | `competitor_problems` | competitor, problem text, evidence |
| 5 | `customer_feedback` | project, **source_id NOT NULL**, text, optional rating, collected date. No personal identifiers. |
| 5 | `feedback_themes`, `theme_mentions` | themes linked to the feedback rows behind them |
| 6 | `assumptions` | Statement, value, rationale. Kept apart from evidence. |
| 6 | `opportunity_scores` | project, weights, total, coverage, verdict, created time (immutable) |
| 6 | `criterion_scores` | score snapshot, criterion, score (**nullable**), explanation, basis |
| 6 | `score_evidence` | criterion score ↔ evidence |
| 7 | `reports` | project, score snapshot, format, path, checksum, created time |

All the data the requirements list is covered: projects (0001), keywords (0002),
sources (0001), competitors (MS4), customer feedback (MS5), opportunity scores
(MS6) and reports (MS7).
