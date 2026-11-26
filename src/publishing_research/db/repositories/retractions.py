import sqlite3

from publishing_research.db.repositories import insert_row, to_model
from publishing_research.domain.retraction import Retraction, RetractionCreate


class RetractionRepository:
    def __init__(self, connection: sqlite3.Connection) -> None:
        self._connection = connection

    def retract_source(self, source_id: int, data: RetractionCreate) -> Retraction:
        return self._add({"source_id": source_id, "reason": data.reason})

    def retract_evidence(self, evidence_id: int, data: RetractionCreate) -> Retraction:
        return self._add({"evidence_id": evidence_id, "reason": data.reason})

    def for_source(self, source_id: int) -> Retraction | None:
        row = self._connection.execute(
            "SELECT * FROM retractions WHERE source_id = ?", (source_id,)
        ).fetchone()
        return None if row is None else to_model(Retraction, row)

    def for_evidence(self, evidence_id: int) -> Retraction | None:
        row = self._connection.execute(
            "SELECT * FROM retractions WHERE evidence_id = ?", (evidence_id,)
        ).fetchone()
        return None if row is None else to_model(Retraction, row)

    def list_for_project(self, project_id: int) -> list[Retraction]:
        rows = self._connection.execute(
            """
            SELECT r.* FROM retractions AS r
            LEFT JOIN evidence AS e ON e.id = r.evidence_id
            JOIN sources AS s ON s.id = coalesce(r.source_id, e.source_id)
            WHERE s.project_id = ?
            ORDER BY r.id
            """,
            (project_id,),
        ).fetchall()
        return [to_model(Retraction, row) for row in rows]

    def _add(self, values: dict[str, object]) -> Retraction:
        retraction_id = insert_row(
            self._connection, "retractions", values, timestamp_column="retracted_at"
        )
        row = self._connection.execute(
            "SELECT * FROM retractions WHERE id = ?", (retraction_id,)
        ).fetchone()
        return to_model(Retraction, row)
