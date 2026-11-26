-- Milestone 2 hardening: import provenance rules.
-- Do not add BEGIN or COMMIT. Never edit this file after release; add a new one.
--
-- TRIGGERS ONLY. No table, column, index or row is added or changed, so data saved
-- before this migration is neither rewritten nor re-judged: every rule applies to new
-- rows only. Provenance is read from research_runs.parameters, which migration 0002
-- already makes impossible to rewrite. The application is the primary check; these
-- rules back it up. They cannot verify that recorded values are truthful.

-- A batch for an imported file must record its provenance.
CREATE TRIGGER import_batches_need_provenance
BEFORE INSERT ON import_batches
WHEN EXISTS (SELECT 1 FROM sources
             WHERE id = NEW.source_id AND collection_method IN ('file_import', 'sample_data'))
     AND NOT EXISTS (
         SELECT 1 FROM research_runs
         WHERE id = NEW.run_id
           AND json_extract(parameters, '$.provenance_version') IS 1
           AND json_extract(parameters, '$.fingerprint_version') IS 1
           AND length(coalesce(json_extract(parameters, '$.content_fingerprint'), '')) = 64
           AND length(coalesce(json_extract(parameters, '$.figures_fingerprint'), '')) = 64)
BEGIN
    SELECT RAISE(ABORT, 'a file import must record its provenance');
END;

-- Recorded metric type, source type and synthetic flag must match what is saved.
CREATE TRIGGER import_batches_provenance_matches
BEFORE INSERT ON import_batches
WHEN EXISTS (SELECT 1 FROM research_runs
             WHERE id = NEW.run_id
               AND json_extract(parameters, '$.provenance_version') IS NOT NULL)
     AND NOT EXISTS (
         SELECT 1 FROM research_runs AS r JOIN sources AS s ON s.id = NEW.source_id
         WHERE r.id = NEW.run_id
           AND json_extract(r.parameters, '$.metric_type') IS
               CASE NEW.import_type
                   WHEN 'keyword_metrics' THEN 'search_volume' ELSE 'relative_interest' END
           AND json_extract(r.parameters, '$.source_type') IS s.source_type
           AND json_extract(r.parameters, '$.synthetic') IS s.is_synthetic
           AND CASE NEW.import_type
                   WHEN 'google_trends' THEN s.source_type = 'google_trends_export'
                   ELSE s.source_type IN (
                       'data_provider', 'authorised_api', 'public_report', 'web_page')
               END)
BEGIN
    SELECT RAISE(ABORT, 'import provenance does not match the batch and its source');
END;

-- Figures shipped as samples, or already imported into a sample project of this
-- database, can never enter a real project. Retraction does not make them real.
CREATE TRIGGER import_batches_no_synthetic_figures_in_real_project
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
                    SELECT 1
                    FROM import_batches AS b
                    JOIN research_runs AS br ON br.id = b.run_id
                    JOIN research_projects AS p ON p.id = b.project_id
                    WHERE p.is_sample = 1
                      AND json_extract(br.parameters, '$.figures_fingerprint')
                          = json_extract(r.parameters, '$.figures_fingerprint'))))
BEGIN
    SELECT RAISE(ABORT, 'synthetic sample figures cannot be imported into a real project');
END;

-- The same parsed data needs a recorded reason to be imported again into a project.
CREATE TRIGGER import_batches_no_duplicate_content
BEFORE INSERT ON import_batches
WHEN EXISTS (
    SELECT 1 FROM research_runs AS r
    WHERE r.id = NEW.run_id
      AND trim(coalesce(json_extract(r.parameters, '$.same_content_reason'), ''),
               ' ' || char(9, 10, 13)) = ''
      AND EXISTS (
          SELECT 1
          FROM import_batches AS b
          JOIN research_runs AS br ON br.id = b.run_id
          WHERE b.project_id = NEW.project_id
            AND json_extract(br.parameters, '$.content_fingerprint')
                = json_extract(r.parameters, '$.content_fingerprint')
            AND NOT EXISTS (SELECT 1 FROM retractions AS x WHERE x.source_id = b.source_id)))
BEGIN
    SELECT RAISE(ABORT, 'this data has already been imported into the project');
END;

-- A search volume cannot be recorded where the wording names Google Trends.
-- (Migration 0002 already covers Trends source types and trends.google. links.)
CREATE TRIGGER evidence_search_volume_does_not_name_google_trends
BEFORE INSERT ON evidence
WHEN (replace(replace(lower(coalesce(NEW.metric_name, '')), ' ', '_'), '-', '_') = 'search_volume'
      OR lower(coalesce(NEW.metric_unit, '')) = 'searches_per_month')
     AND EXISTS (
         SELECT 1 FROM sources AS s
         WHERE s.id = NEW.source_id
           AND (instr(replace(replace(replace(replace(replace(replace(lower(coalesce(s.title, '')), ' ', ''), '-', ''), '_', ''), char(9), ''), char(10), ''), char(13), ''), 'googletrend') > 0
               OR instr(replace(replace(replace(replace(replace(replace(lower(coalesce(s.publisher, '')), ' ', ''), '-', ''), '_', ''), char(9), ''), char(10), ''), char(13), ''), 'googletrend') > 0
               OR instr(replace(replace(replace(replace(replace(replace(lower(coalesce(s.reference, '')), ' ', ''), '-', ''), '_', ''), char(9), ''), char(10), ''), char(13), ''), 'googletrend') > 0
               OR instr(replace(replace(replace(replace(replace(replace(lower(coalesce(s.url, '')), ' ', ''), '-', ''), '_', ''), char(9), ''), char(10), ''), char(13), ''), 'googletrend') > 0
               OR instr(replace(replace(replace(replace(replace(replace(lower(coalesce(NEW.method_note, '')), ' ', ''), '-', ''), '_', ''), char(9), ''), char(10), ''), char(13), ''), 'googletrend') > 0))
BEGIN
    SELECT RAISE(ABORT, 'Google Trends is relative_interest, never search volume');
END;
