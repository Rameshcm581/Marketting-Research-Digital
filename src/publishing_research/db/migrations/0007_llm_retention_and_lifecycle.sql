-- Milestone 3, step 3.1.1: retention of stored request text, and the lifecycle of a
-- request up to and past the point where it can no longer be stopped.
-- Do not add BEGIN or COMMIT. Never edit this file after release; add a new one.
--
-- The exact text of each request moves out of llm_requests into a table of its own,
-- so that it can be deleted while everything else about the request is kept. The
-- text is copied, the copy is checked, and only then is the old column dropped. All
-- of this runs in the migration runner's single transaction. No row is deleted, and
-- no source, evidence, keyword or project table is touched.

CREATE TABLE llm_request_content (
    request_id INTEGER PRIMARY KEY REFERENCES llm_requests (id) ON DELETE RESTRICT,
    content    TEXT NOT NULL CHECK (json_valid(content))
) STRICT;

-- Creation and expiry. Kept for good, also after the text is deleted.
CREATE TABLE llm_request_retention (
    request_id INTEGER PRIMARY KEY REFERENCES llm_requests (id) ON DELETE RESTRICT,
    created_at TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    -- 90 days, to within a second.
    CHECK (coalesce(abs(julianday(expires_at) - julianday(created_at) - 90) < 0.00002, 0))
) STRICT;

CREATE TABLE llm_deletion_batches (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    cause        TEXT NOT NULL CHECK (cause IN ('retention', 'explicit')),
    reason       TEXT NOT NULL
                 CHECK (length(trim(reason, ' ' || char(9, 10, 13))) > 0
                        AND length(reason) <= 1000),
    selection    TEXT NOT NULL CHECK (json_valid(selection)),
    requested_at TEXT NOT NULL
) STRICT;

CREATE TABLE llm_content_deletions (
    request_id INTEGER PRIMARY KEY REFERENCES llm_requests (id) ON DELETE RESTRICT,
    batch_id   INTEGER NOT NULL REFERENCES llm_deletion_batches (id) ON DELETE RESTRICT,
    deleted_at TEXT NOT NULL
) STRICT;

-- Written only after the database files have been cleaned. A batch without one
-- was interrupted: its text is gone from the tables but may remain in the files.
CREATE TABLE llm_deletion_cleanups (
    batch_id     INTEGER PRIMARY KEY REFERENCES llm_deletion_batches (id) ON DELETE RESTRICT,
    completed_at TEXT NOT NULL
) STRICT;

-- The states a request passes through after it is approved. "Previewed" comes
-- before approval and is not stored: previewing writes nothing.
CREATE TABLE llm_request_events (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    request_id  INTEGER NOT NULL REFERENCES llm_requests (id) ON DELETE RESTRICT,
    state       TEXT NOT NULL CHECK (state IN (
                    'approved', 'queued', 'transmitting', 'transmitted', 'failed',
                    'cancelled')),
    detail      TEXT CHECK (detail IS NULL OR length(detail) <= 1000),
    recorded_at TEXT NOT NULL
) STRICT;

CREATE INDEX idx_llm_request_events_request ON llm_request_events (request_id);

-- Move what migrations 0005 and 0006 recorded.

INSERT INTO llm_request_content (request_id, content)
SELECT id, content FROM llm_requests;

INSERT INTO llm_request_retention (request_id, created_at, expires_at)
SELECT id, requested_at, strftime('%Y-%m-%dT%H:%M:%f+00:00', requested_at, '+90 days')
FROM llm_requests;

-- Earlier requests were recorded immediately before sending. One without an outcome
-- may have been sent, so it is left as transmitting and never as unsent.
INSERT INTO llm_request_events (request_id, state, detail, recorded_at)
SELECT id, 'approved', 'recorded by migration 0007', requested_at
FROM llm_requests ORDER BY id;

INSERT INTO llm_request_events (request_id, state, detail, recorded_at)
SELECT id, 'queued', 'recorded by migration 0007', requested_at
FROM llm_requests ORDER BY id;

INSERT INTO llm_request_events (request_id, state, detail, recorded_at)
SELECT id, 'transmitting', 'recorded by migration 0007', requested_at
FROM llm_requests ORDER BY id;

INSERT INTO llm_request_events (request_id, state, detail, recorded_at)
SELECT request_id, CASE status WHEN 'succeeded' THEN 'transmitted' ELSE 'failed' END,
       'recorded by migration 0007', finished_at
FROM llm_request_outcomes ORDER BY request_id;

-- Stop the whole upgrade unless every request's text and dates were copied exactly.
CREATE TABLE llm_migration_0007_check (
    every_row_copied INTEGER NOT NULL CHECK (every_row_copied = 1)
) STRICT;

INSERT INTO llm_migration_0007_check
SELECT count(*) = 0
FROM llm_requests AS q
LEFT JOIN llm_request_content AS c ON c.request_id = q.id
LEFT JOIN llm_request_retention AS t ON t.request_id = q.id
WHERE c.content IS NOT q.content OR t.request_id IS NULL;

DROP TABLE llm_migration_0007_check;

ALTER TABLE llm_requests DROP COLUMN content;

-- The record of a request is complete before it is approved.

CREATE TRIGGER llm_request_content_only_at_approval
BEFORE INSERT ON llm_request_content
WHEN EXISTS (SELECT 1 FROM llm_request_events WHERE request_id = NEW.request_id)
     OR EXISTS (SELECT 1 FROM llm_content_deletions WHERE request_id = NEW.request_id)
BEGIN
    SELECT RAISE(ABORT, 'request content is written once, before approval, and never put back');
END;

CREATE TRIGGER llm_request_evidence_only_at_approval
BEFORE INSERT ON llm_request_evidence
WHEN EXISTS (SELECT 1 FROM llm_request_events WHERE request_id = NEW.request_id)
BEGIN
    SELECT RAISE(ABORT, 'records cannot be added to a request after its approval');
END;

CREATE TRIGGER llm_request_keywords_only_at_approval
BEFORE INSERT ON llm_request_keywords
WHEN EXISTS (SELECT 1 FROM llm_request_events WHERE request_id = NEW.request_id)
BEGIN
    SELECT RAISE(ABORT, 'records cannot be added to a request after its approval');
END;

-- Lifecycle.

CREATE TRIGGER llm_request_events_follow_the_lifecycle
BEFORE INSERT ON llm_request_events
WHEN NOT (
    CASE coalesce((SELECT state FROM llm_request_events
                   WHERE request_id = NEW.request_id ORDER BY id DESC LIMIT 1), 'none')
        WHEN 'none' THEN NEW.state = 'approved'
        WHEN 'approved' THEN NEW.state IN ('queued', 'cancelled')
        WHEN 'queued' THEN NEW.state IN ('transmitting', 'cancelled')
        WHEN 'transmitting' THEN NEW.state IN ('transmitted', 'failed')
        ELSE 0  -- a finished request never moves again
    END)
BEGIN
    SELECT RAISE(ABORT, 'a request cannot move to that state from its present one');
END;

-- THE BOUNDARY. Once a request is "transmitting" it cannot be recalled, so every
-- permission is checked again at that moment, in the same transaction.
CREATE TRIGGER llm_request_events_transmit_only_if_still_permitted
BEFORE INSERT ON llm_request_events
WHEN NEW.state = 'transmitting' AND (
    NOT EXISTS (
        SELECT 1
        FROM llm_requests AS q
        JOIN research_projects AS p ON p.id = q.project_id
        WHERE q.id = NEW.request_id AND p.status = 'active'
          AND (q.provider_kind = 'offline' OR p.is_sample = 0))
    OR EXISTS (
        -- evidence: its grant, itself and its source
        SELECT 1
        FROM llm_request_evidence AS l
        JOIN llm_requests AS q ON q.id = l.request_id
        JOIN evidence AS e ON e.id = l.evidence_id
        JOIN sources AS s ON s.id = e.source_id
        WHERE l.request_id = NEW.request_id
          AND (s.llm_use_permission <> 'allowed' OR s.is_marketplace_content = 1
               OR (q.provider_kind = 'external' AND s.is_synthetic = 1)
               OR EXISTS (SELECT 1 FROM llm_grant_revocations AS v WHERE v.grant_id = l.grant_id)
               OR EXISTS (SELECT 1 FROM llm_source_revocations AS v WHERE v.source_id = s.id)
               OR EXISTS (SELECT 1 FROM retractions AS r WHERE r.source_id = s.id)
               OR EXISTS (SELECT 1 FROM retractions AS r WHERE r.evidence_id = e.id)))
    OR EXISTS (
        -- keywords: the import that brought each one in
        SELECT 1
        FROM llm_request_keywords AS l
        JOIN llm_requests AS q ON q.id = l.request_id
        JOIN keywords AS k ON k.id = l.keyword_id AND k.origin = 'imported'
        JOIN import_batches AS b ON b.run_id = k.run_id
        JOIN sources AS s ON s.id = b.source_id
        WHERE l.request_id = NEW.request_id
          AND (s.llm_use_permission <> 'allowed' OR s.is_marketplace_content = 1
               OR (q.provider_kind = 'external' AND s.is_synthetic = 1)
               OR EXISTS (SELECT 1 FROM llm_source_revocations AS v WHERE v.source_id = s.id)
               OR EXISTS (SELECT 1 FROM retractions AS r WHERE r.source_id = s.id)))
    OR EXISTS (
        -- and every measurement linked to each one
        SELECT 1
        FROM llm_request_keywords AS l
        JOIN llm_requests AS q ON q.id = l.request_id
        JOIN keyword_metrics AS m ON m.keyword_id = l.keyword_id
        JOIN evidence AS e ON e.id = m.evidence_id
        JOIN sources AS s ON s.id = e.source_id
        WHERE l.request_id = NEW.request_id
          AND (s.llm_use_permission <> 'allowed' OR s.is_marketplace_content = 1
               OR (q.provider_kind = 'external' AND s.is_synthetic = 1)
               OR EXISTS (SELECT 1 FROM llm_source_revocations AS v WHERE v.source_id = s.id)
               OR EXISTS (SELECT 1 FROM retractions AS r WHERE r.source_id = s.id)
               OR EXISTS (SELECT 1 FROM retractions AS r WHERE r.evidence_id = e.id))))
BEGIN
    SELECT RAISE(ABORT, 'a permission was withdrawn; this request may not be transmitted');
END;

CREATE TRIGGER llm_request_events_match_the_outcome
BEFORE INSERT ON llm_request_events
WHEN (NEW.state = 'transmitted'
      AND NOT EXISTS (SELECT 1 FROM llm_request_outcomes
                      WHERE request_id = NEW.request_id AND status = 'succeeded'))
     OR (NEW.state = 'failed'
         AND NOT EXISTS (SELECT 1 FROM llm_request_outcomes
                         WHERE request_id = NEW.request_id
                           AND status IN ('failed', 'interrupted')))
BEGIN
    SELECT RAISE(ABORT, 'the state does not match the recorded outcome');
END;

CREATE TRIGGER llm_request_outcomes_only_while_transmitting
BEFORE INSERT ON llm_request_outcomes
WHEN (SELECT state FROM llm_request_events
      WHERE request_id = NEW.request_id ORDER BY id DESC LIMIT 1) IS NOT 'transmitting'
BEGIN
    SELECT RAISE(ABORT, 'only a request being transmitted can have an outcome');
END;

-- Deletion.

CREATE TRIGGER llm_content_deletions_only_when_finished
BEFORE INSERT ON llm_content_deletions
WHEN coalesce((SELECT state FROM llm_request_events
               WHERE request_id = NEW.request_id ORDER BY id DESC LIMIT 1), '')
     NOT IN ('transmitted', 'failed', 'cancelled')
BEGIN
    SELECT RAISE(ABORT, 'only the text of a finished request can be deleted');
END;

CREATE TRIGGER llm_content_deletions_retention_only_when_expired
BEFORE INSERT ON llm_content_deletions
WHEN EXISTS (SELECT 1 FROM llm_deletion_batches
             WHERE id = NEW.batch_id AND cause = 'retention')
     AND NOT EXISTS (SELECT 1 FROM llm_request_retention
                     WHERE request_id = NEW.request_id
                       AND julianday(NEW.deleted_at) >= julianday(expires_at))
BEGIN
    SELECT RAISE(ABORT, 'this request has not reached the end of its retention period');
END;

CREATE TRIGGER llm_request_content_delete_needs_record
BEFORE DELETE ON llm_request_content
WHEN NOT EXISTS (SELECT 1 FROM llm_content_deletions WHERE request_id = OLD.request_id)
BEGIN
    SELECT RAISE(ABORT, 'record the deletion before deleting request content');
END;

CREATE TRIGGER llm_request_content_no_update
BEFORE UPDATE ON llm_request_content
BEGIN
    SELECT RAISE(ABORT, 'stored request content cannot be edited');
END;

-- Append-only history.

CREATE TRIGGER llm_request_retention_no_update
BEFORE UPDATE ON llm_request_retention
BEGIN
    SELECT RAISE(ABORT, 'retention records are append-only');
END;

CREATE TRIGGER llm_request_retention_no_delete
BEFORE DELETE ON llm_request_retention
BEGIN
    SELECT RAISE(ABORT, 'retention records are append-only');
END;

CREATE TRIGGER llm_request_events_no_update
BEFORE UPDATE ON llm_request_events
BEGIN
    SELECT RAISE(ABORT, 'request lifecycle records are append-only');
END;

CREATE TRIGGER llm_request_events_no_delete
BEFORE DELETE ON llm_request_events
BEGIN
    SELECT RAISE(ABORT, 'request lifecycle records are append-only');
END;

CREATE TRIGGER llm_deletion_batches_no_update
BEFORE UPDATE ON llm_deletion_batches
BEGIN
    SELECT RAISE(ABORT, 'deletion records are append-only');
END;

CREATE TRIGGER llm_deletion_batches_no_delete
BEFORE DELETE ON llm_deletion_batches
BEGIN
    SELECT RAISE(ABORT, 'deletion records are append-only');
END;

CREATE TRIGGER llm_content_deletions_no_update
BEFORE UPDATE ON llm_content_deletions
BEGIN
    SELECT RAISE(ABORT, 'deletion records are append-only');
END;

CREATE TRIGGER llm_content_deletions_no_delete
BEFORE DELETE ON llm_content_deletions
BEGIN
    SELECT RAISE(ABORT, 'deletion records are append-only');
END;

CREATE TRIGGER llm_deletion_cleanups_no_update
BEFORE UPDATE ON llm_deletion_cleanups
BEGIN
    SELECT RAISE(ABORT, 'deletion records are append-only');
END;

CREATE TRIGGER llm_deletion_cleanups_no_delete
BEFORE DELETE ON llm_deletion_cleanups
BEGIN
    SELECT RAISE(ABORT, 'deletion records are append-only');
END;
