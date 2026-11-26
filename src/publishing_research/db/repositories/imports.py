import sqlite3
from datetime import date
from typing import Any

from publishing_research.db.repositories import insert_row, to_model
from publishing_research.domain.enums import ImportType
from publishing_research.domain.imports import IDENTIFYING_REASONS, ImportBatch
from publishing_research.domain.provenance import DataPoint

# Batches with their run, project kind and whether their source is retracted.
_BATCHES_WITH_PROVENANCE = """
    SELECT b.* FROM import_batches AS b
    JOIN research_runs AS r ON r.id = b.run_id
    JOIN research_projects AS p ON p.id = b.project_id
"""
_ACTIVE = "NOT EXISTS (SELECT 1 FROM retractions AS x WHERE x.source_id = b.source_id)"


class ImportRepository:
    def __init__(self, connection: sqlite3.Connection) -> None:
        self._connection = connection

    def add(self, values: dict[str, Any]) -> ImportBatch:
        batch_id = insert_row(
            self._connection, "import_batches", values, timestamp_column="imported_at"
        )
        row = self._connection.execute(
            "SELECT * FROM import_batches WHERE id = ?", (batch_id,)
        ).fetchone()
        return to_model(ImportBatch, row)

    def find_active_duplicate(self, project_id: int, checksum: str) -> ImportBatch | None:
        """An earlier import of the same bytes whose source has not been retracted."""
        row = self._connection.execute(
            """
            SELECT b.* FROM import_batches AS b
            WHERE b.project_id = ? AND b.checksum = ?
              AND NOT EXISTS (SELECT 1 FROM retractions AS r WHERE r.source_id = b.source_id)
            """,
            (project_id, checksum),
        ).fetchone()
        return None if row is None else to_model(ImportBatch, row)

    def _batches(self, where: str, parameters: tuple[Any, ...]) -> list[ImportBatch]:
        """`where` is fixed text from this module; every value is a bound parameter."""
        rows = self._connection.execute(
            f"{_BATCHES_WITH_PROVENANCE} WHERE {where} ORDER BY b.id", parameters
        ).fetchall()
        return [to_model(ImportBatch, row) for row in rows]

    def active_with_content(self, project_id: int, fingerprint: str) -> list[ImportBatch]:
        """Unretracted batches of a project that recorded this content fingerprint."""
        return self._batches(
            "b.project_id = ? AND json_extract(r.parameters, '$.content_fingerprint') = ?"
            f" AND {_ACTIVE}",
            (project_id, fingerprint),
        )

    def active_with_figures(self, project_id: int, fingerprint: str) -> list[ImportBatch]:
        """Unretracted batches of a project that recorded these figures."""
        return self._batches(
            "b.project_id = ? AND json_extract(r.parameters, '$.figures_fingerprint') = ?"
            f" AND {_ACTIVE}",
            (project_id, fingerprint),
        )

    def sample_batches_with_figures(self, fingerprint: str) -> list[ImportBatch]:
        """Batches in any sample project, retracted ones included."""
        return self._batches(
            "p.is_sample = 1 AND json_extract(r.parameters, '$.figures_fingerprint') = ?",
            (fingerprint,),
        )

    def real_batches_with_figures(self, fingerprint: str) -> list[ImportBatch]:
        """Batches in any real project that recorded these figures."""
        return self._batches(
            "p.is_sample = 0 AND json_extract(r.parameters, '$.figures_fingerprint') = ?",
            (fingerprint,),
        )

    def is_identified_synthetic(self, batch: ImportBatch) -> bool:
        """Whether the batch's own record identifies its data as synthetic.

        Batches saved before reasons were recorded are not identified.
        """
        rows = self._connection.execute(
            "SELECT j.value FROM research_runs AS r,"
            " json_each(r.parameters, '$.synthetic_reasons') AS j WHERE r.id = ?",
            (batch.run_id,),
        ).fetchall()
        return any(row[0] in IDENTIFYING_REASONS for row in rows)

    def add_history_override(self, batch_id: int, matched_batch_id: int, reason: str) -> None:
        values = {
            "import_batch_id": batch_id,
            "matched_batch_id": matched_batch_id,
            "reason": reason,
        }
        insert_row(
            self._connection, "sample_history_overrides", values, timestamp_column="recorded_at"
        )

    def unfingerprinted_like(
        self, import_type: ImportType, data_rows: int, stored: int, skipped: int
    ) -> list[ImportBatch]:
        """Batches saved before fingerprints were recorded that could hold the same data."""
        return self._batches(
            "json_extract(r.parameters, '$.content_fingerprint') IS NULL AND b.import_type = ?"
            " AND b.data_rows = ? AND b.evidence_created = ? AND b.values_skipped = ?",
            (import_type.value, data_rows, stored, skipped),
        )

    def is_active_in(self, batch: ImportBatch, project_id: int) -> bool:
        row = self._connection.execute(
            f"SELECT 1 FROM import_batches AS b WHERE b.id = ? AND b.project_id = ? AND {_ACTIVE}",  # noqa: S608
            (batch.id, project_id),
        ).fetchone()
        return row is not None

    def is_in_sample_project(self, batch: ImportBatch) -> bool:
        row = self._connection.execute(
            "SELECT is_sample FROM research_projects WHERE id = ?", (batch.project_id,)
        ).fetchone()
        return bool(row[0])

    def stored_points(self, batch: ImportBatch) -> list[DataPoint]:
        """The numeric points a batch saved, read back from its evidence. "<1" is absent."""
        rows = self._connection.execute(
            """
            SELECT k.normalized_text, e.country, e.period_start, e.period_end,
                   e.metric_value, e.classification, e.method_note
            FROM keyword_metrics AS m
            JOIN keywords AS k ON k.id = m.keyword_id
            JOIN evidence AS e ON e.id = m.evidence_id
            WHERE e.source_id = ?
            """,
            (batch.source_id,),
        ).fetchall()
        return [
            DataPoint(
                row["normalized_text"],
                row["country"],
                date.fromisoformat(row["period_start"]),
                date.fromisoformat(row["period_end"]),
                int(row["metric_value"]),
                row["classification"],
                row["method_note"] or "",
            )
            for row in rows
        ]

    def list_for_project(self, project_id: int) -> list[ImportBatch]:
        rows = self._connection.execute(
            "SELECT * FROM import_batches WHERE project_id = ? ORDER BY id", (project_id,)
        ).fetchall()
        return [to_model(ImportBatch, row) for row in rows]
