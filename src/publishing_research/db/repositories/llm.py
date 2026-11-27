"""Evidence grants and the record of approved requests. Everything is append-only."""

import sqlite3
from typing import Any

from publishing_research.db.repositories import insert_row, to_model
from publishing_research.domain.llm import EvidenceGrant, GrantCreate, SourceRevocation

_GRANTS = """
    SELECT g.id, g.evidence_id, g.text_sha256, g.basis, g.granted_at, v.revoked_at
    FROM llm_evidence_grants AS g
    LEFT JOIN llm_grant_revocations AS v ON v.grant_id = g.id
"""


class LlmRepository:
    def __init__(self, connection: sqlite3.Connection) -> None:
        self._connection = connection

    # ---- permission

    def add_grant(self, evidence_id: int, data: GrantCreate) -> int:
        values = {"evidence_id": evidence_id, **data.model_dump()}
        return insert_row(
            self._connection, "llm_evidence_grants", values, timestamp_column="granted_at"
        )

    def revoke_grant(self, grant_id: int, reason: str) -> None:
        values = {"grant_id": grant_id, "reason": reason}
        insert_row(self._connection, "llm_grant_revocations", values, timestamp_column="revoked_at")

    def get_grant(self, grant_id: int) -> EvidenceGrant | None:
        row = self._connection.execute(f"{_GRANTS} WHERE g.id = ?", (grant_id,)).fetchone()
        return None if row is None else to_model(EvidenceGrant, row)

    def grants_for_project(self, project_id: int) -> list[EvidenceGrant]:
        rows = self._connection.execute(
            f"{_GRANTS} JOIN evidence AS e ON e.id = g.evidence_id"
            " JOIN sources AS s ON s.id = e.source_id"
            " WHERE s.project_id = ? ORDER BY g.id",
            (project_id,),
        ).fetchall()
        return [to_model(EvidenceGrant, row) for row in rows]

    def active_grants(self, project_id: int) -> dict[int, EvidenceGrant]:
        """Evidence ID to its one unrevoked grant."""
        return {g.evidence_id: g for g in self.grants_for_project(project_id) if g.is_active}

    # ---- revoking a source's permission

    def revoke_source(self, source_id: int, reason: str) -> None:
        values = {"source_id": source_id, "reason": reason}
        insert_row(
            self._connection, "llm_source_revocations", values, timestamp_column="revoked_at"
        )

    def source_revocation(self, source_id: int) -> SourceRevocation | None:
        row = self._connection.execute(
            "SELECT * FROM llm_source_revocations WHERE source_id = ?", (source_id,)
        ).fetchone()
        return None if row is None else to_model(SourceRevocation, row)

    def revoked_sources(self, project_id: int) -> set[int]:
        rows = self._connection.execute(
            "SELECT v.source_id FROM llm_source_revocations AS v"
            " JOIN sources AS s ON s.id = v.source_id WHERE s.project_id = ?",
            (project_id,),
        ).fetchall()
        return {row["source_id"] for row in rows}

    def can_hold_revocations(self) -> bool:
        """False only for a schema from before migration 0006, which can hold none.
        Commands refuse such a database; tests of upgrades still read one."""
        row = self._connection.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'llm_source_revocations'"
        ).fetchone()
        return row is not None

    # ---- keyword provenance

    def import_sources(self, project_id: int) -> dict[int, int]:
        """Imported keyword ID to the source of the import that first brought it in."""
        rows = self._connection.execute(
            "SELECT k.id, b.source_id FROM keywords AS k"
            " JOIN import_batches AS b ON b.run_id = k.run_id"
            " WHERE k.project_id = ? AND k.origin = 'imported'",
            (project_id,),
        ).fetchall()
        return {row["id"]: row["source_id"] for row in rows}

    # ---- execution log

    def count_requests(self, project_id: int, content_sha256: str) -> int:
        row = self._connection.execute(
            "SELECT count(*) FROM llm_requests WHERE project_id = ? AND content_sha256 = ?",
            (project_id, content_sha256),
        ).fetchone()
        return int(row[0])

    def add_request(self, values: dict[str, Any]) -> int:
        return insert_row(self._connection, "llm_requests", values, timestamp_column="requested_at")

    def add_request_evidence(
        self, request_id: int, evidence_id: int, grant_id: int, text_sha256: str
    ) -> None:
        values = {
            "request_id": request_id,
            "evidence_id": evidence_id,
            "grant_id": grant_id,
            "text_sha256": text_sha256,
        }
        insert_row(self._connection, "llm_request_evidence", values, timestamp_column="recorded_at")

    def add_request_keyword(self, request_id: int, keyword_id: int) -> None:
        values = {"request_id": request_id, "keyword_id": keyword_id}
        insert_row(self._connection, "llm_request_keywords", values, timestamp_column="recorded_at")

    def add_outcome(self, values: dict[str, Any]) -> None:
        insert_row(self._connection, "llm_request_outcomes", values, timestamp_column="finished_at")
