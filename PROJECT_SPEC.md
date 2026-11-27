# Project Specification: Digital Publishing Market Research Assistant

## 1. Objective

A local research assistant that helps a digital publishing business decide which
product niches are worth pursuing. It collects and organises evidence, scores
opportunities, and produces reports. **It does not invent market data.**

Products in scope: coloring books, children's activity books, educational
ebooks, adult coloring books, printable digital products.

**User:** one person or a very small team, on one machine. No accounts, no
multi-tenancy, no hosted deployment.

## 2. Principles

These override feature requests when the two conflict.

| ID | Principle | How it is enforced |
|----|-----------|--------------------|
| P1 | No fabricated statistics. | Numbers enter only through evidence records or deterministic calculations over them. LLM output is never stored as evidence. |
| P2 | Every factual claim is traceable. | Evidence cannot exist without a source. A source needs a URL or a written reference, a collection date and a country. Reports cite evidence IDs. |
| P3 | Estimates and assumptions are labelled. | Evidence is classified `observed`, `reported` or `estimate`; an estimate requires a method note. Assumptions are stored separately and can never be cited as evidence. |
| P4 | Suggestions are not data. | A keyword is "data-supported" only if a valid, unretracted metric above zero is linked to a source. This is derived when read, never stored as a flag. |
| P5 | Missing data is not positive evidence. | An unscored criterion contributes 0 points. Weights are not redistributed. |
| P6 | Respect platform terms. | No marketplace scrapers. No CAPTCHA, login, paywall or rate-limit bypass. |
| P7 | Content goes to Claude only when permitted. | Deny by default. See §6. |
| P8 | Sample data cannot pass as real data. | Synthetic sources are flagged and the database only accepts them inside sample projects. Imports also refuse identified synthetic figures in real projects (§3B). Edited copies cannot be recognised. |
| P9 | Cheap to run. | Works fully offline. Every paid feature is optional, off by default and capped. |

## 3. Functional requirements

The MS column is the delivery milestone (see `DEVELOPMENT_PLAN.md`).

### A. Research project creation (MS1)

| Field | Rules |
|-------|-------|
| Name | Required, unique ignoring ASCII case, up to 120 characters |
| Product category | `coloring_book`, `childrens_activity_book`, `educational_ebook`, `adult_coloring_book`, `printable_digital_product` |
| Product niche | Required, up to 200 characters |
| Target audience | Required, up to 500 characters |
| Target country | ISO 3166-1 alpha-2 code, or `WW` for worldwide |
| Language | ISO 639-1 code, optionally with a region (`en`, `pt-BR`) |
| Product format | `paperback`, `hardcover`, `spiral_bound`, `ebook_epub`, `ebook_pdf`, `printable_pdf`, `digital_bundle` |
| Research keywords | 1–50 entries, each up to 100 characters; whitespace normalised, duplicates removed ignoring case |

Projects can be created, listed, viewed, archived and restored. They are not
hard-deleted, so research history stays traceable. New dates, here and in
evidence and imports, must be written `YYYY-MM-DD`.

### B. Keyword research (MS2)

Produces primary, secondary and long-tail keywords, search intent, related
product ideas and seasonal opportunities.

- Each keyword records its origin: `user_entered`, `rule_generated`,
  `llm_generated` or `imported`. Origin is how it first entered the project and
  never changes. MS2 creates no `llm_generated` keywords.
- A keyword is one record per project, matched ignoring case, spacing and Unicode
  form. The user's keywords are always recorded first, whether research or an
  import comes first.
- Support status is derived (P4). UI and reports show **Suggestion (unverified)**
  or **Supported by data** with the source and date.
- Intent, tier, seasonality and product ideas produced by rules or a model are
  labelled as suggestions. All rule-generated keywords are marked as suggestions.
  Imported keywords have no tier.
- Google Trends values are **relative interest, not search volume**, and are never
  presented or combined as volume.

#### Rules for support (MS2)

A metric supports a keyword only if **all** of these hold:

1. It links the keyword to evidence whose source belongs to the same project.
2. The evidence holds that metric in its fixed unit: `search_volume` in
   `searches_per_month` (a whole number), or `relative_interest` in `index_0_100`
   (0–100).
3. `search_volume` comes from a `data_provider`, `authorised_api`,
   `public_report` or `web_page` source that does not link to Google Trends.
   `relative_interest` comes from a `google_trends_export` source.
4. Neither the evidence nor its source is retracted.
5. The value is **above zero** (P5). A Trends 0 is not a count and does not show
   that there were no searches.

An `estimate` can support a keyword; its label is shown. Data for another country
also counts and is flagged. "Supported" says that data exists, **not** that demand
is strong. No minimum level of demand is defined; that belongs to scoring (MS6).

Only imports create metric links. Manually added evidence supports no keyword.

#### Generation (MS2)

- Deterministic templates. The rules version is saved with each run. English only.
- Audience phrases are added only for words found in the target audience.
- Seasonal calendars exist for `AU`, `CA`, `GB`, `IN` and `US`. Other countries,
  including `WW`, get no seasonal ideas. Months are when an occasion falls, not
  measured demand.
- Ideas carry no figures and have no support status.

#### CSV imports (MS2)

Formats are in `README.md`. Every file is fully validated before anything is
written, with errors reported by row and column. An import is one transaction.
`<1` in a Trends export is counted but not stored; no number is invented for it.
Two Trends layouts are read and never mixed. The `Time` layout (plain term
headings, weekly) has been checked against **one** real export; the
`Day`/`Week`/`Month` layout has **never** been checked against one
(`TRENDS_VALIDATION.md`). Country and collection date always come from the user.
For the `Time` layout, which names no geography, the country cannot be verified;
file names are never used to supply it.

#### Provenance and duplicates (MS2 hardening)

1. Every import records its metric type, source type, synthetic flag, file
   checksum, and fingerprints of the parsed data. The record cannot be changed.
2. Metric type follows the importer and file layout: `import keywords` requires a
   `search_volume` column and records `search_volume`; `import trends` records
   `relative_interest`. The user states the source type.
3. A new `search_volume` record, imported or manual, is rejected if its
   descriptive text names Google Trends. This judges wording only; the true origin
   of a number cannot be verified.
4. A real project always rejects, with no override: a file with the synthetic
   marker; figures equal to a shipped sample file's; and an identified synthetic
   dataset, meaning figures that a sample project of the same database recorded
   from a marked file, shipped content or an explicit synthetic declaration.
   Other figures found in sample-project history are rejected by default. The user
   may override that one check with a non-empty reason. The reason, this import's
   ID, each matched sample import's ID and the time are kept, append-only.
4a. Importing into a sample project data that is not marked, shipped or already
   identified requires the user to confirm it as sample-project history, or to
   declare it synthetic. Confirmed data is not recorded as identified synthetic,
   although everything in a sample project carries the sample-data flag (P8).
4b. A read-only audit reports possible misclassification and synthetic data in
   existing records. It changes nothing (`AUDIT.md`).
5. Within a project, an identical file is rejected, and so is a different file with
   the same parsed data, unless the earlier source is retracted. For the second
   case only, the user may give a reason, which is recorded. Imports are never
   merged. Other projects are unaffected.
6. These rules apply to new records. Existing records are not re-judged.

### C. Market research (MS3)

Evidence may come from web search, Google Trends, public market reports and
approved data providers. Each item stores the source URL (or reference),
collection date, country and supporting excerpt or measurement.

- Baseline: manual entry and CSV import. This needs no API key. MS2 provides
  both for sources, evidence and keyword figures.
- Google Trends: import of CSV files the user exports from the Trends website.
  Google's official Trends API was still an application-only alpha when checked
  ([Google's page](https://developers.google.com/search/apis/trends), checked
  2026-11-26). An adapter is possible if the user is granted access. Unofficial
  scraping libraries are not used.
- Web search (optional): Claude's web search tool. Results start as
  `pending review` and do not count as evidence until a person approves them.
- Third-party providers: adapter interface only. None is bundled; each needs the
  user's own licence.

### D. Competitor analysis (MS4)

Input: the user's own observations, authorised APIs, licensed providers and
permitted public sources (manual entry or CSV).

Records product name, price with currency and observation date, format, target
audience, positioning, differentiation, customer problems and a **required**
source reference. Prices in different currencies are never averaged together;
there is no automatic currency conversion in the MVP.

### E. Customer problem analysis (MS5)

Input: permitted feedback and survey responses (CSV or manual), each linked to a
source.

Identifies complaints, missing features, expectations, purchasing preferences,
price sensitivity and differentiation opportunities.

- Baseline: keyword and theme tagging that runs locally, plus manual tags.
- Optional: Claude-assisted theming, limited to content that passes §6.
- Every theme reports its mention count, sample size and the feedback IDs behind
  it. A small sample is flagged as such.
- Names, email addresses and other personal identifiers are not needed and must
  not be imported. The importer warns when it detects them.

### F. Niche scoring (MS6)

| Criterion | Default weight |
|-----------|----------------|
| Customer demand | 25% |
| Competition opportunity | 20% |
| Differentiation | 20% |
| Customer problems | 15% |
| Production feasibility | 10% |
| Profit potential | 10% |

Rules:

1. Weights are configurable and must total 100%.
2. Each criterion scores 0–100 **or is unscored**. A score needs at least one
   supporting evidence record and a written explanation.
3. `total = Σ(weight × score)`, with unscored criteria counted as 0. Weights are
   **not** renormalised, so removing data can never raise a total.
4. `coverage` is the share of weight that has a score. It is always shown next to
   the total. Below 60% (configurable), the result is **Insufficient evidence**
   and the niche is not recommended or ranked above sufficiently evidenced ones.
5. Absence is not opportunity. Having no competitors recorded leaves competition
   opportunity unscored. It also requires a minimum number of recorded
   competitors (default 5). Having no complaints recorded leaves customer
   problems unscored.
6. Production feasibility rests on the user's own assessment and is labelled
   **self-assessed**.
7. Profit potential is an **estimate** calculated from stated costs, fees and
   observed prices. Its assumptions are listed beside it.
8. Each saved score is an immutable snapshot of weights, inputs and evidence IDs.

A score is a decision aid for comparing niches. It is not a sales forecast.

### G. Reports (MS7)

Sections: Executive Summary; Market Overview; Keyword Research; Market Demand
Analysis; Competitor Comparison; Customer Problem Analysis; Pricing
Opportunities; Niche Opportunity Scores; Product Recommendations; Risks and
Limitations; Recommended Next Steps.

Formats: Markdown, Excel, PDF, all rendered from one report model so their
content matches.

- Factual statements carry citation markers that resolve to a source appendix.
- A section without evidence says so. It is never filled with generic prose.
- Reports from sample projects are marked **SYNTHETIC SAMPLE DATA** on every
  format.

### H. Dashboard (MS8)

Streamlit: project management, keyword comparison, competitor comparison, market
research results, niche scoring, research history, report downloads. It calls the
same services as the command line and contains no business logic.

### I. Database (MS1 onward)

SQLite stores projects, keywords, sources, competitors, customer feedback,
opportunity scores and reports. Tables arrive with the milestone that uses them.
See `DATABASE_SCHEMA.md`.

## 4. Quality requirements

| Requirement | Acceptance measure |
|-------------|--------------------|
| Modular | Layered packages; dependencies point inward (`ARCHITECTURE.md` §2) |
| Validation | All external input passes through Pydantic models |
| Errors | Typed application errors; the CLI shows a readable message, not a traceback, for expected failures |
| Logging | Standard `logging`; no secrets or feedback text in logs |
| Tests | `pytest`; each milestone's exit criteria pass before the next starts; coverage at least 85% |
| Static checks | `ruff` and `mypy --strict` pass |
| Configuration | Environment variables or `.env`; no hardcoded keys |
| Documentation | README plus these four documents, updated with each milestone |

## 5. Out of scope for the MVP

- Marketplace scraping or browser automation against marketplaces
- Autonomous multi-step agents
- Estimating sales volume or revenue from marketplace rank or review counts
- Automatic currency conversion
- Multi-user access, authentication, cloud hosting
- Generating the books or listing them for sale

## 6. Third-party content and Claude

The application cannot interpret a platform's terms, and this project has **not**
reviewed the current terms of Amazon, Etsy or any other platform. The user is
responsible for checking them. The software therefore takes the cautious side:

1. Each source has an LLM permission: `unknown` (default), `allowed` or
   `prohibited`. Only `allowed` content can be sent.
2. `allowed` requires a written basis, for example "my own survey" or "licence
   clause 4.2 permits AI processing".
3. Marketplace content is **always blocked** in the MVP; `allowed` never
   overrides it. A source is marked automatically when its URL, title, reference
   or publisher has a recognised marketplace link, or its title, reference or
   publisher names Amazon, Etsy, Payhip, Gumroad, Society6 or Zazzle. The user
   marks others. The same rules run whenever permission is checked, so older
   records are covered. Any code that sends evidence must also refuse evidence
   text containing a marketplace link. Recognition works from lists and wording,
   errs towards blocking and can still miss content (README, "Marketplace
   content"), so rule 1 is the main safeguard.
4. Planned web search excludes recognised marketplace domains, so that their pages
   do not reach the model through search results.

5. A retracted source is blocked, whatever permission it had.
6. Each evidence record also needs its own grant, given for the exact text that
   would be sent. No grant means blocked. Grants can be revoked.
7. A keyword can be sent only if every source that supplied or measured it passes
   these rules and none is retracted. An imported keyword needs such a source.
8. Sample projects and synthetic records may be used only with the offline fake
   provider. These rules apply to **every** model provider, and one gateway
   enforces them.
9. A source's permission for LLM use can be revoked without retracting the source.
   Revocation covers its evidence and keywords and cannot be undone.
10. The fake provider is for tests, development and sample projects. Real providers
    are unavailable until the durable budget ledger is implemented.
11. Permissions are checked again in the transaction that marks a request as
    transmitting, immediately before it is sent. After that it cannot be recalled.
12. The exact text of a request is kept 90 days. It is deleted only on command,
    with a dry run available; everything else about the request is kept. Original
    source and evidence records are never deleted by this.

Rule 3 is stricter than the requirement ("where terms prohibit"). Relaxing it for
a licensed case should be a deliberate code change after the terms are reviewed.

Text the user types into project fields (niche, audience, keywords) is treated as
the user's own. Do not paste marketplace listings into those fields. **Imported**
keyword text is not covered by this: it is checked against the permissions of the
sources it came from (rule 7).
