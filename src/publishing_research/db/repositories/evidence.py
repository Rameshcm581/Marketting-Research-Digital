import sqlite3

from publishing_research.db.repositories import insert_row, to_model
from publishing_research.domain.evidence import Evidence, EvidenceCreate, Source, SourceCreate


class EvidenceRepository:
    """Sources and evidence. There are deliberately no update or delete methods."""

    def __init__(self, connection: sqlite3.Connection) -> None:
        self._connection = connection

    def add_source(self, project_id: int, data: SourceCreate) -> Source:
        values = data.model_dump(mode="json")
        values["project_id"] = project_id
        source = self.get_source(insert_row(self._connection, "sources", values))
        assert source is not None  # noqa: S101
        return source

    def get_source(self, source_id: int) -> Source | None:
        row = self._connection.execute(
            "SELECT * FROM sources WHERE id = ?", (source_id,)
        ).fetchone()
        return None if row is None else to_model(Source, row)

    def list_sources(self, project_id: int) -> list[Source]:
        rows = self._connection.execute(
            "SELECT * FROM sources WHERE project_id = ? ORDER BY id", (project_id,)
        ).fetchall()
        return [to_model(Source, row) for row in rows]

    def add_evidence(self, data: EvidenceCreate) -> Evidence:
        """`data.country` must already be resolved by the service."""
        values = data.model_dump(mode="json")
        evidence = self.get_evidence(insert_row(self._connection, "evidence", values))
        assert evidence is not None  # noqa: S101
        return evidence

    def get_evidence(self, evidence_id: int) -> Evidence | None:
        row = self._connection.execute(
            "SELECT * FROM evidence WHERE id = ?", (evidence_id,)
        ).fetchone()
        return None if row is None else to_model(Evidence, row)

    def list_evidence(self, project_id: int) -> list[Evidence]:
        rows = self._connection.execute(
            "SELECT evidence.* FROM evidence JOIN sources ON sources.id = evidence.source_id"
            " WHERE sources.project_id = ? ORDER BY evidence.id",
            (project_id,),
        ).fetchall()
        return [to_model(Evidence, row) for row in rows]
