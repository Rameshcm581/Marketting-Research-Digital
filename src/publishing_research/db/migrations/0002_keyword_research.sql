-- Milestone 2: research runs, CSV imports, retractions and keyword research.
-- Do not add BEGIN or COMMIT. Never edit this file after release; add a new one.
--
-- There is deliberately no "supported" column anywhere. Whether data supports a
-- keyword is derived from keyword_metrics, evidence and retractions when read.

CREATE TABLE research_runs (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id  INTEGER NOT NULL REFERENCES research_projects (id) ON DELETE RESTRICT,
    agent       TEXT NOT NULL CHECK (agent IN (
                    'keyword_research', 'keyword_metrics_import', 'google_trends_import')),
    parameters  TEXT NOT NULL CHECK (json_valid(parameters)),
    status      TEXT NOT NULL CHECK (status IN ('running', 'completed', 'failed')),
    started_at  TEXT NOT NULL,
    finished_at TEXT,
    CHECK ((status = 'running') = (finished_at IS NULL))
) STRICT;

CREATE INDEX idx_research_runs_project ON research_runs (project_id);

CREATE TABLE import_batches (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id       INTEGER NOT NULL REFERENCES research_projects (id) ON DELETE RESTRICT,
    run_id           INTEGER NOT NULL UNIQUE REFERENCES research_runs (id) ON DELETE RESTRICT,
    source_id        INTEGER NOT NULL UNIQUE REFERENCES sources (id) ON DELETE RESTRICT,
    import_type      TEXT NOT NULL CHECK (import_type IN ('keyword_metrics', 'google_trends')),
    file_name        TEXT NOT NULL CHECK (length(trim(file_name)) BETWEEN 1 AND 255),
    checksum         TEXT NOT NULL
                     CHECK (length(checksum) = 64 AND checksum NOT GLOB '*[^0-9a-f]*'),
    data_rows        INTEGER NOT NULL CHECK (data_rows > 0),
    evidence_created INTEGER NOT NULL CHECK (evidence_created > 0),
    keywords_created INTEGER NOT NULL CHECK (keywords_created >= 0),
    values_skipped   INTEGER NOT NULL CHECK (values_skipped >= 0),
    imported_at      TEXT NOT NULL
) STRICT;

CREATE INDEX idx_import_batches_checksum ON import_batches (project_id, checksum);

CREATE TABLE retractions (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    source_id    INTEGER UNIQUE REFERENCES sources (id) ON DELETE RESTRICT,
    evidence_id  INTEGER UNIQUE REFERENCES evidence (id) ON DELETE RESTRICT,
    reason       TEXT NOT NULL
                 CHECK (length(trim(reason, ' ' || char(9, 10, 13))) > 0
                        AND length(reason) <= 1000),
    retracted_at TEXT NOT NULL,
    CHECK ((source_id IS NULL) <> (evidence_id IS NULL))
) STRICT;

CREATE TABLE keywords (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id      INTEGER NOT NULL REFERENCES research_projects (id) ON DELETE RESTRICT,
    run_id          INTEGER NOT NULL REFERENCES research_runs (id) ON DELETE RESTRICT,
    text            TEXT NOT NULL CHECK (length(trim(text)) BETWEEN 1 AND 100),
    -- Unicode case folding is done by the application; SQLite only folds ASCII.
    normalized_text TEXT NOT NULL CHECK (length(normalized_text) > 0),
    tier            TEXT CHECK (tier IN ('primary', 'secondary', 'long_tail')),
    intent          TEXT NOT NULL CHECK (intent IN (
                        'informational', 'commercial', 'transactional', 'navigational',
                        'unclassified')),
    intent_signal   TEXT,
    origin          TEXT NOT NULL CHECK (origin IN (
                        'user_entered', 'rule_generated', 'llm_generated', 'imported')),
    created_at      TEXT NOT NULL,
    UNIQUE (project_id, normalized_text),
    CHECK (origin = 'imported' OR tier IS NOT NULL)
) STRICT;

CREATE TABLE keyword_metrics (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    keyword_id  INTEGER NOT NULL REFERENCES keywords (id) ON DELETE RESTRICT,
    evidence_id INTEGER NOT NULL UNIQUE REFERENCES evidence (id) ON DELETE RESTRICT,
    metric_kind TEXT NOT NULL CHECK (metric_kind IN ('search_volume', 'relative_interest')),
    created_at  TEXT NOT NULL
) STRICT;

CREATE INDEX idx_keyword_metrics_keyword ON keyword_metrics (keyword_id);

CREATE TABLE keyword_ideas (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id       INTEGER NOT NULL REFERENCES research_projects (id) ON DELETE RESTRICT,
    run_id           INTEGER NOT NULL REFERENCES research_runs (id) ON DELETE RESTRICT,
    idea_type        TEXT NOT NULL CHECK (idea_type IN (
                         'related_product', 'seasonal_opportunity')),
    title            TEXT NOT NULL CHECK (length(trim(title)) BETWEEN 1 AND 200),
    normalized_title TEXT NOT NULL CHECK (length(normalized_title) > 0),
    rationale        TEXT NOT NULL CHECK (length(trim(rationale)) BETWEEN 1 AND 500),
    origin           TEXT NOT NULL CHECK (origin IN ('rule_generated', 'llm_generated')),
    occasion         TEXT,
    months           TEXT CHECK (months IS NULL OR months NOT GLOB '*[^0-9,]*'),
    country          TEXT CHECK (country IS NULL OR country GLOB '[A-Z][A-Z]'),
    created_at       TEXT NOT NULL,
    UNIQUE (project_id, idea_type, normalized_title),
    CHECK (CASE idea_type
               WHEN 'seasonal_opportunity'
                   THEN occasion IS NOT NULL AND months IS NOT NULL AND country IS NOT NULL
               ELSE occasion IS NULL AND months IS NULL AND country IS NULL
           END)
) STRICT;

-- Research runs: may be finished once; nothing else about them changes.

CREATE TRIGGER research_runs_finish_only
BEFORE UPDATE ON research_runs
WHEN NOT (OLD.status = 'running' AND NEW.status <> 'running'
          AND NEW.id = OLD.id AND NEW.project_id = OLD.project_id
          AND NEW.agent = OLD.agent AND NEW.parameters = OLD.parameters
          AND NEW.started_at = OLD.started_at)
BEGIN
    SELECT RAISE(ABORT, 'research runs can only be finished once');
END;

CREATE TRIGGER research_runs_no_delete
BEFORE DELETE ON research_runs
BEGIN
    SELECT RAISE(ABORT, 'research runs are append-only');
END;

-- Project isolation: nothing may connect two projects.

CREATE TRIGGER keywords_belong_to_open_run
BEFORE INSERT ON keywords
WHEN NOT EXISTS (SELECT 1 FROM research_runs
                 WHERE id = NEW.run_id AND project_id = NEW.project_id AND status = 'running')
BEGIN
    SELECT RAISE(ABORT, 'a keyword must belong to a running run of the same project');
END;

CREATE TRIGGER keyword_ideas_belong_to_open_run
BEFORE INSERT ON keyword_ideas
WHEN NOT EXISTS (SELECT 1 FROM research_runs
                 WHERE id = NEW.run_id AND project_id = NEW.project_id AND status = 'running')
BEGIN
    SELECT RAISE(ABORT, 'a keyword idea must belong to a running run of the same project');
END;

CREATE TRIGGER import_batches_consistent
BEFORE INSERT ON import_batches
WHEN NOT EXISTS (SELECT 1 FROM research_runs
                 WHERE id = NEW.run_id AND project_id = NEW.project_id AND status = 'running'
                   AND agent = NEW.import_type || '_import')
     OR NOT EXISTS (SELECT 1 FROM sources
                    WHERE id = NEW.source_id AND project_id = NEW.project_id)
BEGIN
    SELECT RAISE(ABORT, 'an import batch must match a run and a source of the same project');
END;

-- A file can be imported again only after its earlier source has been retracted.
CREATE TRIGGER import_batches_no_duplicate_file
BEFORE INSERT ON import_batches
WHEN EXISTS (SELECT 1 FROM import_batches AS earlier
             WHERE earlier.project_id = NEW.project_id AND earlier.checksum = NEW.checksum
               AND NOT EXISTS (SELECT 1 FROM retractions
                               WHERE retractions.source_id = earlier.source_id))
BEGIN
    SELECT RAISE(ABORT, 'this file has already been imported into the project');
END;

-- New rules on existing tables. They apply to new rows only.

CREATE TRIGGER evidence_not_on_retracted_source
BEFORE INSERT ON evidence
WHEN EXISTS (SELECT 1 FROM retractions WHERE source_id = NEW.source_id)
BEGIN
    SELECT RAISE(ABORT, 'evidence cannot be added to a retracted source');
END;

-- Google Trends figures are relative interest and can never be recorded as anything else.
CREATE TRIGGER evidence_google_trends_is_relative_interest
BEFORE INSERT ON evidence
WHEN NEW.metric_name IS NOT NULL
     AND EXISTS (SELECT 1 FROM sources
                 WHERE id = NEW.source_id
                   AND (source_type = 'google_trends_export'
                        OR lower(coalesce(url, '')) LIKE '%trends.google.%'
                        OR lower(coalesce(reference, '')) LIKE '%trends.google.%'))
     AND NOT (NEW.metric_name = 'relative_interest'
              AND NEW.metric_unit IS 'index_0_100'
              AND coalesce(NEW.metric_value BETWEEN 0 AND 100, 0))
BEGIN
    SELECT RAISE(ABORT, 'Google Trends metrics must be relative_interest, index_0_100, 0 to 100');
END;

-- A keyword metric must be a valid, active, sourced measurement from the same project.
CREATE TRIGGER keyword_metrics_must_be_valid
BEFORE INSERT ON keyword_metrics
WHEN NOT EXISTS (
    SELECT 1
    FROM keywords AS k, evidence AS e
    JOIN sources AS s ON s.id = e.source_id
    WHERE k.id = NEW.keyword_id
      AND e.id = NEW.evidence_id
      AND s.project_id = k.project_id
      AND e.metric_name = NEW.metric_kind
      AND (
          (NEW.metric_kind = 'relative_interest'
           AND s.source_type = 'google_trends_export'
           AND e.metric_unit = 'index_0_100'
           AND e.metric_value BETWEEN 0 AND 100)
          OR
          (NEW.metric_kind = 'search_volume'
           AND s.source_type IN ('data_provider', 'authorised_api', 'public_report', 'web_page')
           AND lower(coalesce(s.url, '')) NOT LIKE '%trends.google.%'
           AND lower(coalesce(s.reference, '')) NOT LIKE '%trends.google.%'
           AND e.metric_unit = 'searches_per_month'
           AND e.metric_value >= 0
           AND e.metric_value = round(e.metric_value))
      )
      AND NOT EXISTS (SELECT 1 FROM retractions AS r
                      WHERE r.evidence_id = e.id OR r.source_id = s.id)
)
BEGIN
    SELECT RAISE(ABORT, 'keyword metric is not a valid sourced measurement for this project');
END;

-- Append-only history.

CREATE TRIGGER import_batches_no_update
BEFORE UPDATE ON import_batches
BEGIN
    SELECT RAISE(ABORT, 'import batches are append-only');
END;

CREATE TRIGGER import_batches_no_delete
BEFORE DELETE ON import_batches
BEGIN
    SELECT RAISE(ABORT, 'import batches are append-only');
END;

CREATE TRIGGER retractions_no_update
BEFORE UPDATE ON retractions
BEGIN
    SELECT RAISE(ABORT, 'retractions are append-only');
END;

CREATE TRIGGER retractions_no_delete
BEFORE DELETE ON retractions
BEGIN
    SELECT RAISE(ABORT, 'retractions are append-only');
END;

CREATE TRIGGER keywords_no_update
BEFORE UPDATE ON keywords
BEGIN
    SELECT RAISE(ABORT, 'keywords are append-only');
END;

CREATE TRIGGER keywords_no_delete
BEFORE DELETE ON keywords
BEGIN
    SELECT RAISE(ABORT, 'keywords are append-only');
END;

CREATE TRIGGER keyword_metrics_no_update
BEFORE UPDATE ON keyword_metrics
BEGIN
    SELECT RAISE(ABORT, 'keyword metrics are append-only');
END;

CREATE TRIGGER keyword_metrics_no_delete
BEFORE DELETE ON keyword_metrics
BEGIN
    SELECT RAISE(ABORT, 'keyword metrics are append-only');
END;

CREATE TRIGGER keyword_ideas_no_update
BEFORE UPDATE ON keyword_ideas
BEGIN
    SELECT RAISE(ABORT, 'keyword ideas are append-only');
END;

CREATE TRIGGER keyword_ideas_no_delete
BEFORE DELETE ON keyword_ideas
BEGIN
    SELECT RAISE(ABORT, 'keyword ideas are append-only');
END;
