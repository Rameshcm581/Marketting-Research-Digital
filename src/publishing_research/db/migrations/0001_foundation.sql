-- Milestone 1: research projects, sources and evidence.
-- Do not add BEGIN or COMMIT. Never edit this file after release; add a new one.

CREATE TABLE research_projects (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    name            TEXT NOT NULL COLLATE NOCASE UNIQUE
                    CHECK (length(trim(name)) BETWEEN 1 AND 120),
    category        TEXT NOT NULL CHECK (category IN (
                        'coloring_book', 'childrens_activity_book', 'educational_ebook',
                        'adult_coloring_book', 'printable_digital_product')),
    niche           TEXT NOT NULL CHECK (length(trim(niche)) BETWEEN 1 AND 200),
    target_audience TEXT NOT NULL CHECK (length(trim(target_audience)) BETWEEN 1 AND 500),
    target_country  TEXT NOT NULL CHECK (target_country GLOB '[A-Z][A-Z]'),
    language        TEXT NOT NULL CHECK (length(language) IN (2, 5)),
    product_format  TEXT NOT NULL CHECK (product_format IN (
                        'paperback', 'hardcover', 'spiral_bound', 'ebook_epub',
                        'ebook_pdf', 'printable_pdf', 'digital_bundle')),
    status          TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'archived')),
    is_sample       INTEGER NOT NULL DEFAULT 0 CHECK (is_sample IN (0, 1)),
    created_at      TEXT NOT NULL,
    updated_at      TEXT NOT NULL
) STRICT;

CREATE TABLE project_seed_keywords (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id INTEGER NOT NULL REFERENCES research_projects (id) ON DELETE RESTRICT,
    position   INTEGER NOT NULL CHECK (position >= 0),
    keyword    TEXT NOT NULL COLLATE NOCASE CHECK (length(trim(keyword)) BETWEEN 1 AND 100),
    UNIQUE (project_id, position),
    UNIQUE (project_id, keyword)
) STRICT;

CREATE TABLE sources (
    id                     INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id             INTEGER NOT NULL
                           REFERENCES research_projects (id) ON DELETE RESTRICT,
    source_type            TEXT NOT NULL CHECK (source_type IN (
                               'web_page', 'public_report', 'google_trends_export',
                               'data_provider', 'authorised_api', 'user_observation',
                               'survey', 'customer_feedback')),
    title                  TEXT NOT NULL CHECK (length(trim(title)) BETWEEN 1 AND 300),
    url                    TEXT CHECK (url IS NULL OR url LIKE 'http://%' OR url LIKE 'https://%'),
    reference              TEXT CHECK (reference IS NULL OR length(trim(reference)) > 0),
    publisher              TEXT,
    collected_on           TEXT NOT NULL
                           CHECK (date(collected_on) IS NOT NULL
                                  AND date(collected_on) = collected_on),
    country                TEXT NOT NULL CHECK (country GLOB '[A-Z][A-Z]'),
    collection_method      TEXT NOT NULL CHECK (collection_method IN (
                               'manual_entry', 'file_import', 'api', 'llm_web_search',
                               'sample_data')),
    llm_use_permission     TEXT NOT NULL DEFAULT 'unknown'
                           CHECK (llm_use_permission IN ('unknown', 'allowed', 'prohibited')),
    llm_permission_basis   TEXT,
    is_marketplace_content INTEGER NOT NULL DEFAULT 0 CHECK (is_marketplace_content IN (0, 1)),
    is_synthetic           INTEGER NOT NULL DEFAULT 0 CHECK (is_synthetic IN (0, 1)),
    created_at             TEXT NOT NULL,
    CHECK (url IS NOT NULL OR reference IS NOT NULL),
    CHECK (source_type <> 'web_page' OR url IS NOT NULL),
    CHECK (llm_use_permission <> 'allowed'
           OR (llm_permission_basis IS NOT NULL AND length(trim(llm_permission_basis)) > 0)),
    CHECK (NOT (is_marketplace_content = 1 AND llm_use_permission = 'allowed')),
    CHECK ((is_synthetic = 1) = (collection_method = 'sample_data'))
) STRICT;

CREATE INDEX idx_sources_project ON sources (project_id);

CREATE TABLE evidence (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    source_id      INTEGER NOT NULL REFERENCES sources (id) ON DELETE RESTRICT,
    classification TEXT NOT NULL CHECK (classification IN ('observed', 'reported', 'estimate')),
    excerpt        TEXT NOT NULL
                   CHECK (length(trim(excerpt, ' ' || char(9, 10, 13))) > 0
                          AND length(excerpt) <= 4000),
    metric_name    TEXT,
    metric_value   REAL CHECK (metric_value IS NULL OR metric_value
                       BETWEEN -1.7976931348623157e308 AND 1.7976931348623157e308),
    metric_unit    TEXT,
    method_note    TEXT,
    country        TEXT NOT NULL CHECK (country GLOB '[A-Z][A-Z]'),
    period_start   TEXT CHECK (period_start IS NULL
                       OR (date(period_start) IS NOT NULL AND date(period_start) = period_start)),
    period_end     TEXT CHECK (period_end IS NULL
                       OR (date(period_end) IS NOT NULL AND date(period_end) = period_end)),
    created_at     TEXT NOT NULL,
    CHECK ((metric_name IS NULL) = (metric_value IS NULL)
           AND (metric_name IS NULL) = (metric_unit IS NULL)),
    CHECK (classification <> 'estimate'
           OR (method_note IS NOT NULL AND length(trim(method_note)) > 0)),
    CHECK (period_start IS NULL OR period_end IS NULL OR period_end >= period_start)
) STRICT;

CREATE INDEX idx_evidence_source ON evidence (source_id);

CREATE TRIGGER research_projects_no_delete
BEFORE DELETE ON research_projects
BEGIN
    SELECT RAISE(ABORT, 'research projects cannot be deleted; archive them');
END;

CREATE TRIGGER research_projects_sample_flag_immutable
BEFORE UPDATE OF is_sample ON research_projects
WHEN NEW.is_sample <> OLD.is_sample
BEGIN
    SELECT RAISE(ABORT, 'the sample flag cannot change');
END;

CREATE TRIGGER sources_synthetic_only_in_sample
BEFORE INSERT ON sources
WHEN NEW.is_synthetic = 1
     AND (SELECT is_sample FROM research_projects WHERE id = NEW.project_id) IS NOT 1
BEGIN
    SELECT RAISE(ABORT, 'synthetic sources are only allowed in sample projects');
END;

CREATE TRIGGER sources_no_update
BEFORE UPDATE ON sources
BEGIN
    SELECT RAISE(ABORT, 'sources are append-only');
END;

CREATE TRIGGER sources_no_delete
BEFORE DELETE ON sources
BEGIN
    SELECT RAISE(ABORT, 'sources are append-only');
END;

CREATE TRIGGER evidence_no_update
BEFORE UPDATE ON evidence
BEGIN
    SELECT RAISE(ABORT, 'evidence is append-only');
END;

CREATE TRIGGER evidence_no_delete
BEFORE DELETE ON evidence
BEGIN
    SELECT RAISE(ABORT, 'evidence is append-only');
END;
