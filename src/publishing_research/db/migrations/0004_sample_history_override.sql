-- Milestone 2 refinement: sample-project history may be overridden; synthetic data may not.
-- Do not add BEGIN or COMMIT. Never edit this file after release; add a new one.
--
-- Migration 0003 refused, in a real project, ANY figures once imported into a sample
-- project. That also blocked real data that had merely been tried out in one.
--
-- This migration replaces that ONE trigger with two narrower rules and adds one
-- append-only table. No existing table, column or row is changed, and every rule
-- applies to new rows only. All other triggers stay as they were.

DROP TRIGGER import_batches_no_synthetic_figures_in_real_project;

-- The audit trail of every override: one row per sample-project batch matched.
CREATE TABLE sample_history_overrides (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    import_batch_id  INTEGER NOT NULL REFERENCES import_batches (id) ON DELETE RESTRICT,
    matched_batch_id INTEGER NOT NULL REFERENCES import_batches (id) ON DELETE RESTRICT,
    reason           TEXT NOT NULL
                     CHECK (length(trim(reason, ' ' || char(9, 10, 13))) > 0
                            AND length(reason) <= 500),
    recorded_at      TEXT NOT NULL,
    UNIQUE (import_batch_id, matched_batch_id),
    CHECK (import_batch_id <> matched_batch_id)
) STRICT;

-- ABSOLUTE: no override exists for synthetic data. A real project refuses shipped
-- sample figures, a run that itself records a synthetic reason, and figures that
-- any sample-project record identifies as synthetic.
CREATE TRIGGER import_batches_no_identified_synthetic_in_real_project
BEFORE INSERT ON import_batches
WHEN EXISTS (SELECT 1 FROM research_projects WHERE id = NEW.project_id AND is_sample = 0)
     AND EXISTS (
         SELECT 1 FROM research_runs AS r
         WHERE r.id = NEW.run_id
           AND (json_extract(r.parameters, '$.figures_fingerprint') IN (
                    'f73926bf3ec302145843853a049fbe806c4e0d43f1b38c209cd87aafa0422b76',
                    '5fb9ed0bd605df5017d27197e5376f50636d2a90fdc0518eba21a01bdfdc5345'
                )
                OR EXISTS (
                    SELECT 1 FROM json_each(r.parameters, '$.synthetic_reasons')
                    WHERE value IN ('file_marker', 'shipped_sample_content',
                                    'declared_synthetic', 'identified_earlier'))
                OR EXISTS (
                    SELECT 1
                    FROM import_batches AS b
                    JOIN research_runs AS br ON br.id = b.run_id
                    JOIN research_projects AS p ON p.id = b.project_id
                    WHERE p.is_sample = 1
                      AND json_extract(br.parameters, '$.figures_fingerprint')
                          = json_extract(r.parameters, '$.figures_fingerprint')
                      AND EXISTS (
                          SELECT 1 FROM json_each(br.parameters, '$.synthetic_reasons')
                          WHERE value IN ('file_marker', 'shipped_sample_content',
                                          'declared_synthetic', 'identified_earlier')))))
BEGIN
    SELECT RAISE(ABORT, 'synthetic sample figures cannot be imported into a real project');
END;

-- DEFAULT: figures in sample-project history need an override that gives a reason
-- and names every matching sample-project batch.
CREATE TRIGGER import_batches_sample_history_needs_override
BEFORE INSERT ON import_batches
WHEN EXISTS (SELECT 1 FROM research_projects WHERE id = NEW.project_id AND is_sample = 0)
     AND EXISTS (
         SELECT 1
         FROM research_runs AS r
         JOIN research_runs AS br
           ON json_extract(br.parameters, '$.figures_fingerprint')
              = json_extract(r.parameters, '$.figures_fingerprint')
         JOIN import_batches AS b ON b.run_id = br.id
         JOIN research_projects AS p ON p.id = b.project_id
         WHERE r.id = NEW.run_id
           AND p.is_sample = 1
           AND (trim(coalesce(json_extract(r.parameters, '$.history_override_reason'), ''),
                     ' ' || char(9, 10, 13)) = ''
                OR NOT EXISTS (
                    SELECT 1 FROM json_each(r.parameters, '$.history_override_matches')
                    WHERE value = b.id)))
BEGIN
    SELECT RAISE(ABORT, 'figures in sample-project history need a recorded override');
END;

-- A recorded override must be real: a real project, a reason, and only
-- sample-project batches that hold these figures. (Batches saved without a
-- fingerprint can only be compared by the application.)
CREATE TRIGGER import_batches_history_override_is_applicable
BEFORE INSERT ON import_batches
WHEN EXISTS (
         SELECT 1 FROM research_runs AS r
         WHERE r.id = NEW.run_id
           AND (json_extract(r.parameters, '$.history_override_reason') IS NOT NULL
                OR EXISTS (
                    SELECT 1 FROM json_each(r.parameters, '$.history_override_matches'))))
     AND NOT EXISTS (
         SELECT 1
         FROM research_runs AS r
         JOIN research_projects AS target ON target.id = NEW.project_id
         WHERE r.id = NEW.run_id
           AND target.is_sample = 0
           AND trim(coalesce(json_extract(r.parameters, '$.history_override_reason'), ''),
                    ' ' || char(9, 10, 13)) <> ''
           AND EXISTS (SELECT 1 FROM json_each(r.parameters, '$.history_override_matches'))
           AND NOT EXISTS (
               SELECT 1 FROM json_each(r.parameters, '$.history_override_matches') AS m
               WHERE NOT EXISTS (
                   SELECT 1
                   FROM import_batches AS b
                   JOIN research_runs AS br ON br.id = b.run_id
                   JOIN research_projects AS p ON p.id = b.project_id
                   WHERE b.id = m.value
                     AND p.is_sample = 1
                     AND coalesce(json_extract(br.parameters, '$.figures_fingerprint'),
                                  json_extract(r.parameters, '$.figures_fingerprint'))
                         = json_extract(r.parameters, '$.figures_fingerprint'))))
BEGIN
    SELECT RAISE(ABORT, 'a sample-history override must give a reason and name matching sample imports');
END;

-- An audit row must repeat what the unfinished import's own record says.
CREATE TRIGGER sample_history_overrides_match_the_import
BEFORE INSERT ON sample_history_overrides
WHEN NOT EXISTS (
    SELECT 1
    FROM import_batches AS b
    JOIN research_runs AS r ON r.id = b.run_id
    WHERE b.id = NEW.import_batch_id
      AND r.status = 'running'
      AND json_extract(r.parameters, '$.history_override_reason') IS NEW.reason
      AND EXISTS (SELECT 1 FROM json_each(r.parameters, '$.history_override_matches')
                  WHERE value = NEW.matched_batch_id))
BEGIN
    SELECT RAISE(ABORT, 'an override record must match its unfinished import');
END;

-- An import cannot be completed while any override record is missing.
CREATE TRIGGER research_runs_override_audit_is_complete
BEFORE UPDATE ON research_runs
WHEN NEW.status = 'completed'
     AND (SELECT count(*) FROM json_each(NEW.parameters, '$.history_override_matches'))
         <> (SELECT count(*)
             FROM sample_history_overrides AS o
             JOIN import_batches AS b ON b.id = o.import_batch_id
             WHERE b.run_id = NEW.id)
BEGIN
    SELECT RAISE(ABORT, 'every sample-history override must be recorded before the run completes');
END;

CREATE TRIGGER sample_history_overrides_no_update
BEFORE UPDATE ON sample_history_overrides
BEGIN
    SELECT RAISE(ABORT, 'sample-history override records are append-only');
END;

CREATE TRIGGER sample_history_overrides_no_delete
BEFORE DELETE ON sample_history_overrides
BEGIN
    SELECT RAISE(ABORT, 'sample-history override records are append-only');
END;
