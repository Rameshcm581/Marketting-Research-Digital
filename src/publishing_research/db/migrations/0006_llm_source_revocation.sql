-- Milestone 3, step 3.1 hardening: withdraw a source's permission for LLM use
-- without retracting the source.
-- Do not add BEGIN or COMMIT. Never edit this file after release; add a new one.
--
-- Sources are append-only, so their recorded permission cannot be edited. Revoking
-- every evidence grant did not stop the source's keywords from being sent, and
-- retracting the source also withdraws its figures from all other research.
--
-- One new table and five triggers. No existing table, trigger, column or row is
-- changed. A revocation only takes permission away and cannot be undone.

CREATE TABLE llm_source_revocations (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    source_id  INTEGER NOT NULL UNIQUE REFERENCES sources (id) ON DELETE RESTRICT,
    reason     TEXT NOT NULL
               CHECK (length(trim(reason, ' ' || char(9, 10, 13))) > 0
                      AND length(reason) <= 1000),
    revoked_at TEXT NOT NULL
) STRICT;

CREATE TRIGGER llm_source_revocations_no_update
BEFORE UPDATE ON llm_source_revocations
BEGIN
    SELECT RAISE(ABORT, 'LLM source revocations are append-only');
END;

CREATE TRIGGER llm_source_revocations_no_delete
BEFORE DELETE ON llm_source_revocations
BEGIN
    SELECT RAISE(ABORT, 'LLM source revocations are append-only');
END;

-- These add to the rules of 0005, which stay as they are.

CREATE TRIGGER llm_evidence_grants_not_for_revoked_source
BEFORE INSERT ON llm_evidence_grants
WHEN EXISTS (SELECT 1
             FROM evidence AS e
             JOIN llm_source_revocations AS v ON v.source_id = e.source_id
             WHERE e.id = NEW.evidence_id)
BEGIN
    SELECT RAISE(ABORT, 'LLM permission for this source has been revoked');
END;

CREATE TRIGGER llm_request_evidence_not_for_revoked_source
BEFORE INSERT ON llm_request_evidence
WHEN EXISTS (SELECT 1
             FROM evidence AS e
             JOIN llm_source_revocations AS v ON v.source_id = e.source_id
             WHERE e.id = NEW.evidence_id)
BEGIN
    SELECT RAISE(ABORT, 'LLM permission for this source has been revoked');
END;

CREATE TRIGGER llm_request_keywords_not_for_revoked_source
BEFORE INSERT ON llm_request_keywords
WHEN EXISTS (
         -- the import that first brought the keyword in
         SELECT 1
         FROM keywords AS k
         JOIN import_batches AS b ON b.run_id = k.run_id
         JOIN llm_source_revocations AS v ON v.source_id = b.source_id
         WHERE k.id = NEW.keyword_id AND k.origin = 'imported')
     OR EXISTS (
         -- and every measurement linked to it since
         SELECT 1
         FROM keyword_metrics AS m
         JOIN evidence AS e ON e.id = m.evidence_id
         JOIN llm_source_revocations AS v ON v.source_id = e.source_id
         WHERE m.keyword_id = NEW.keyword_id)
BEGIN
    SELECT RAISE(ABORT, 'LLM permission for this source has been revoked');
END;
