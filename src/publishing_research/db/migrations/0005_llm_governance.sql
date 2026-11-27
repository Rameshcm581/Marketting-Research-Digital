-- Milestone 3, step 3.1: permission to send evidence to a model, and a record of
-- every request that was approved for sending.
-- Do not add BEGIN or COMMIT. Never edit this file after release; add a new one.
--
-- Six new tables. No existing table, trigger, column or row is changed.
-- The triggers repeat the application's permission rules as a backstop. They
-- cannot judge what a text says, or check a fingerprint against it.

CREATE TABLE llm_evidence_grants (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    evidence_id INTEGER NOT NULL REFERENCES evidence (id) ON DELETE RESTRICT,
    -- The exact text the user was shown when giving permission.
    text_sha256 TEXT NOT NULL
                CHECK (length(text_sha256) = 64 AND text_sha256 NOT GLOB '*[^0-9a-f]*'),
    basis       TEXT NOT NULL
                CHECK (length(trim(basis, ' ' || char(9, 10, 13))) > 0
                       AND length(basis) <= 1000),
    granted_at  TEXT NOT NULL
) STRICT;

CREATE INDEX idx_llm_evidence_grants_evidence ON llm_evidence_grants (evidence_id);

CREATE TABLE llm_grant_revocations (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    grant_id   INTEGER NOT NULL UNIQUE
               REFERENCES llm_evidence_grants (id) ON DELETE RESTRICT,
    reason     TEXT NOT NULL
               CHECK (length(trim(reason, ' ' || char(9, 10, 13))) > 0
                      AND length(reason) <= 1000),
    revoked_at TEXT NOT NULL
) STRICT;

-- Written before the provider is called. It holds the exact text approved for sending.
CREATE TABLE llm_requests (
    id                     INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id             INTEGER NOT NULL
                           REFERENCES research_projects (id) ON DELETE RESTRICT,
    plan_id                TEXT NOT NULL UNIQUE  -- one approval, one request
                           CHECK (length(plan_id) = 64 AND plan_id NOT GLOB '*[^0-9a-f]*'),
    task                   TEXT NOT NULL CHECK (task IN (
                               'research_summary', 'demand_interpretation',
                               'keyword_expansion')),
    provider               TEXT NOT NULL CHECK (length(provider) BETWEEN 1 AND 120),
    provider_kind          TEXT NOT NULL CHECK (provider_kind IN ('offline', 'external')),
    model                  TEXT NOT NULL CHECK (length(model) BETWEEN 1 AND 120),
    prompt_id              TEXT NOT NULL,
    prompt_version         INTEGER NOT NULL CHECK (prompt_version > 0),
    prompt_sha256          TEXT NOT NULL CHECK (length(prompt_sha256) = 64),
    content                TEXT NOT NULL CHECK (json_valid(content)),
    content_sha256         TEXT NOT NULL CHECK (length(content_sha256) = 64),
    price_entry            TEXT NOT NULL CHECK (json_valid(price_entry)),
    estimated_input_tokens INTEGER NOT NULL CHECK (estimated_input_tokens >= 0),
    max_output_tokens      INTEGER NOT NULL CHECK (max_output_tokens > 0),
    estimated_micro_usd    INTEGER NOT NULL CHECK (estimated_micro_usd >= 0),
    requested_at           TEXT NOT NULL
) STRICT;

CREATE INDEX idx_llm_requests_content ON llm_requests (project_id, content_sha256);

CREATE TABLE llm_request_evidence (
    request_id  INTEGER NOT NULL REFERENCES llm_requests (id) ON DELETE RESTRICT,
    evidence_id INTEGER NOT NULL REFERENCES evidence (id) ON DELETE RESTRICT,
    grant_id    INTEGER NOT NULL REFERENCES llm_evidence_grants (id) ON DELETE RESTRICT,
    text_sha256 TEXT NOT NULL,
    recorded_at TEXT NOT NULL,
    PRIMARY KEY (request_id, evidence_id)
) STRICT;

CREATE TABLE llm_request_keywords (
    request_id  INTEGER NOT NULL REFERENCES llm_requests (id) ON DELETE RESTRICT,
    keyword_id  INTEGER NOT NULL REFERENCES keywords (id) ON DELETE RESTRICT,
    recorded_at TEXT NOT NULL,
    PRIMARY KEY (request_id, keyword_id)
) STRICT;

-- One outcome per request. A request without one was interrupted before it could be
-- recorded; it may have been sent. Unreported usage stays NULL and is never guessed.
CREATE TABLE llm_request_outcomes (
    request_id             INTEGER PRIMARY KEY
                           REFERENCES llm_requests (id) ON DELETE RESTRICT,
    status                 TEXT NOT NULL CHECK (status IN (
                               'succeeded', 'failed', 'interrupted')),
    error_kind             TEXT,
    may_have_been_processed INTEGER NOT NULL CHECK (may_have_been_processed IN (0, 1)),
    stop_reason            TEXT,
    model_reported         TEXT,
    provider_request_id    TEXT,
    input_tokens           INTEGER CHECK (input_tokens >= 0),
    output_tokens          INTEGER CHECK (output_tokens >= 0),
    cached_input_tokens    INTEGER CHECK (cached_input_tokens >= 0),
    reasoning_tokens       INTEGER CHECK (reasoning_tokens >= 0),
    computed_micro_usd     INTEGER CHECK (computed_micro_usd >= 0),
    response_sha256        TEXT CHECK (response_sha256 IS NULL OR length(response_sha256) = 64),
    latency_ms             INTEGER NOT NULL CHECK (latency_ms >= 0),
    finished_at            TEXT NOT NULL,
    CHECK ((status = 'succeeded') = (error_kind IS NULL))
) STRICT;

-- Permission can be granted only for active evidence of an allowed, unmarked source.
CREATE TRIGGER llm_evidence_grants_must_be_permitted
BEFORE INSERT ON llm_evidence_grants
WHEN NOT EXISTS (
    SELECT 1
    FROM evidence AS e
    JOIN sources AS s ON s.id = e.source_id
    JOIN research_projects AS p ON p.id = s.project_id
    WHERE e.id = NEW.evidence_id
      AND p.status = 'active'
      AND s.llm_use_permission = 'allowed'
      AND s.is_marketplace_content = 0
      AND NOT EXISTS (SELECT 1 FROM retractions AS r
                      WHERE r.evidence_id = e.id OR r.source_id = s.id)
)
BEGIN
    SELECT RAISE(ABORT, 'this evidence cannot be permitted for LLM use');
END;

-- At most one live grant, so that revoking it really removes the permission.
CREATE TRIGGER llm_evidence_grants_one_active
BEFORE INSERT ON llm_evidence_grants
WHEN EXISTS (
    SELECT 1 FROM llm_evidence_grants AS g
    WHERE g.evidence_id = NEW.evidence_id
      AND NOT EXISTS (SELECT 1 FROM llm_grant_revocations AS v WHERE v.grant_id = g.id)
)
BEGIN
    SELECT RAISE(ABORT, 'this evidence already has an active grant');
END;

CREATE TRIGGER llm_requests_project_rules
BEFORE INSERT ON llm_requests
WHEN NOT EXISTS (
    SELECT 1 FROM research_projects
    WHERE id = NEW.project_id
      AND status = 'active'
      AND (NEW.provider_kind = 'offline' OR is_sample = 0)
)
BEGIN
    SELECT RAISE(ABORT, 'this project cannot make this LLM request');
END;

CREATE TRIGGER llm_request_evidence_must_be_permitted
BEFORE INSERT ON llm_request_evidence
WHEN EXISTS (SELECT 1 FROM llm_request_outcomes WHERE request_id = NEW.request_id)
     OR NOT EXISTS (
         SELECT 1
         FROM llm_requests AS q
         JOIN evidence AS e ON e.id = NEW.evidence_id
         JOIN sources AS s ON s.id = e.source_id AND s.project_id = q.project_id
         JOIN llm_evidence_grants AS g ON g.id = NEW.grant_id AND g.evidence_id = e.id
         WHERE q.id = NEW.request_id
           AND g.text_sha256 = NEW.text_sha256
           AND s.llm_use_permission = 'allowed'
           AND s.is_marketplace_content = 0
           AND (q.provider_kind = 'offline' OR s.is_synthetic = 0)
           AND NOT EXISTS (SELECT 1 FROM llm_grant_revocations AS v WHERE v.grant_id = g.id)
           AND NOT EXISTS (SELECT 1 FROM retractions AS r
                           WHERE r.evidence_id = e.id OR r.source_id = s.id))
BEGIN
    SELECT RAISE(ABORT, 'this evidence may not be part of this LLM request');
END;

CREATE TRIGGER llm_request_keywords_must_be_permitted
BEFORE INSERT ON llm_request_keywords
WHEN EXISTS (SELECT 1 FROM llm_request_outcomes WHERE request_id = NEW.request_id)
     OR NOT EXISTS (
         SELECT 1
         FROM llm_requests AS q
         JOIN keywords AS k ON k.id = NEW.keyword_id AND k.project_id = q.project_id
         WHERE q.id = NEW.request_id
           AND k.origin <> 'llm_generated'
           AND (k.origin <> 'imported'
                OR EXISTS (SELECT 1 FROM import_batches AS b WHERE b.run_id = k.run_id)))
     OR EXISTS (
         SELECT 1
         FROM (
             -- the import that first brought the keyword in
             SELECT k.id AS keyword_id, b.source_id AS source_id, NULL AS evidence_id
             FROM keywords AS k
             JOIN import_batches AS b ON b.run_id = k.run_id
             WHERE k.origin = 'imported'
             UNION ALL
             -- and every measurement linked to it since
             SELECT m.keyword_id, e.source_id, e.id
             FROM keyword_metrics AS m
             JOIN evidence AS e ON e.id = m.evidence_id
         ) AS a
         JOIN sources AS s ON s.id = a.source_id
         JOIN llm_requests AS q ON q.id = NEW.request_id
         WHERE a.keyword_id = NEW.keyword_id
           AND (s.llm_use_permission <> 'allowed'
                OR s.is_marketplace_content = 1
                OR (q.provider_kind = 'external' AND s.is_synthetic = 1)
                OR EXISTS (SELECT 1 FROM retractions AS r
                           WHERE r.source_id = s.id OR r.evidence_id = a.evidence_id)))
BEGIN
    SELECT RAISE(ABORT, 'this keyword may not be part of this LLM request');
END;

-- Append-only history.

CREATE TRIGGER llm_evidence_grants_no_update
BEFORE UPDATE ON llm_evidence_grants
BEGIN
    SELECT RAISE(ABORT, 'LLM evidence grants are append-only; revoke instead');
END;

CREATE TRIGGER llm_evidence_grants_no_delete
BEFORE DELETE ON llm_evidence_grants
BEGIN
    SELECT RAISE(ABORT, 'LLM evidence grants are append-only; revoke instead');
END;

CREATE TRIGGER llm_grant_revocations_no_update
BEFORE UPDATE ON llm_grant_revocations
BEGIN
    SELECT RAISE(ABORT, 'LLM grant revocations are append-only');
END;

CREATE TRIGGER llm_grant_revocations_no_delete
BEFORE DELETE ON llm_grant_revocations
BEGIN
    SELECT RAISE(ABORT, 'LLM grant revocations are append-only');
END;

CREATE TRIGGER llm_requests_no_update
BEFORE UPDATE ON llm_requests
BEGIN
    SELECT RAISE(ABORT, 'LLM request records are append-only');
END;

CREATE TRIGGER llm_requests_no_delete
BEFORE DELETE ON llm_requests
BEGIN
    SELECT RAISE(ABORT, 'LLM request records are append-only');
END;

CREATE TRIGGER llm_request_evidence_no_update
BEFORE UPDATE ON llm_request_evidence
BEGIN
    SELECT RAISE(ABORT, 'LLM request records are append-only');
END;

CREATE TRIGGER llm_request_evidence_no_delete
BEFORE DELETE ON llm_request_evidence
BEGIN
    SELECT RAISE(ABORT, 'LLM request records are append-only');
END;

CREATE TRIGGER llm_request_keywords_no_update
BEFORE UPDATE ON llm_request_keywords
BEGIN
    SELECT RAISE(ABORT, 'LLM request records are append-only');
END;

CREATE TRIGGER llm_request_keywords_no_delete
BEFORE DELETE ON llm_request_keywords
BEGIN
    SELECT RAISE(ABORT, 'LLM request records are append-only');
END;

CREATE TRIGGER llm_request_outcomes_no_update
BEFORE UPDATE ON llm_request_outcomes
BEGIN
    SELECT RAISE(ABORT, 'LLM request outcomes are append-only');
END;

CREATE TRIGGER llm_request_outcomes_no_delete
BEFORE DELETE ON llm_request_outcomes
BEGIN
    SELECT RAISE(ABORT, 'LLM request outcomes are append-only');
END;
