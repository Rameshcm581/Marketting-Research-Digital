"""Lifecycle, stored text and deletion records of approved requests."""

import sqlite3
from typing import NamedTuple

from publishing_research.db.repositories import insert_row, to_model
from publishing_research.domain.llm import RequestState
from publishing_research.domain.llm_requests import RequestStatus

# The text itself is never selected here: only whether it is stored.
_STATUS = """
    SELECT q.id AS request_id, q.project_id, q.task, q.provider, q.model,
           t.created_at, t.expires_at,
           e.state, e.recorded_at AS state_since,
           EXISTS (SELECT 1 FROM llm_request_content AS c WHERE c.request_id = q.id)
               AS content_stored,
           d.deleted_at AS content_deleted_at,
           d.batch_id IS NOT NULL
               AND NOT EXISTS (SELECT 1 FROM llm_deletion_cleanups AS k
                               WHERE k.batch_id = d.batch_id) AS cleanup_pending
    FROM llm_requests AS q
    JOIN llm_request_retention AS t ON t.request_id = q.id
    JOIN llm_request_events AS e
      ON e.id = (SELECT max(id) FROM llm_request_events WHERE request_id = q.id)
    LEFT JOIN llm_content_deletions AS d ON d.request_id = q.id
"""


class StoredPlan(NamedTuple):
    project_id: int
    plan_id: str
    estimated_micro_usd: int


class LlmRequestRepository:
    def __init__(self, connection: sqlite3.Connection) -> None:
        self._connection = connection

    # ---- the record made at approval

    def add_content(self, request_id: int, content: str) -> None:
        self._connection.execute(
            "INSERT INTO llm_request_content (request_id, content) VALUES (?, ?)",
            (request_id, content),
        )

    def requested_at(self, request_id: int) -> str:
        row = self._connection.execute(
            "SELECT requested_at FROM llm_requests WHERE id = ?", (request_id,)
        ).fetchone()
        return str(row[0])

    def add_retention(self, request_id: int, created_at: str, expires_at: str) -> None:
        self._connection.execute(
            "INSERT INTO llm_request_retention (request_id, created_at, expires_at)"
            " VALUES (?, ?, ?)",
            (request_id, created_at, expires_at),
        )

    def is_recorded(self, request_id: int, plan_id: str) -> bool:
        """The request, its text and its retention dates are all in the database."""
        row = self._connection.execute(
            "SELECT 1 FROM llm_requests AS q"
            " JOIN llm_request_content AS c ON c.request_id = q.id"
            " JOIN llm_request_retention AS t ON t.request_id = q.id"
            " WHERE q.id = ? AND q.plan_id = ?",
            (request_id, plan_id),
        ).fetchone()
        return row is not None

    def stored_plan(self, request_id: int) -> StoredPlan | None:
        row = self._connection.execute(
            "SELECT project_id, plan_id, estimated_micro_usd FROM llm_requests WHERE id = ?",
            (request_id,),
        ).fetchone()
        return None if row is None else StoredPlan(*row)

    # ---- lifecycle

    def add_event(self, request_id: int, state: RequestState, detail: str | None = None) -> None:
        values = {"request_id": request_id, "state": state.value, "detail": detail}
        insert_row(self._connection, "llm_request_events", values, timestamp_column="recorded_at")

    def status(self, request_id: int) -> RequestStatus | None:
        row = self._connection.execute(f"{_STATUS} WHERE q.id = ?", (request_id,)).fetchone()
        return None if row is None else to_model(RequestStatus, row)

    def statuses(self, project_id: int | None = None) -> list[RequestStatus]:
        rows = self._connection.execute(
            f"{_STATUS} WHERE ? IS NULL OR q.project_id = ? ORDER BY q.id",
            (project_id, project_id),
        ).fetchall()
        return [to_model(RequestStatus, row) for row in rows]

    def ids_using_source(self, source_id: int) -> set[int]:
        """Requests that held this source's evidence, or a keyword it supplied."""
        rows = self._connection.execute(
            """
            SELECT l.request_id FROM llm_request_evidence AS l
            JOIN evidence AS e ON e.id = l.evidence_id WHERE e.source_id = :source
            UNION
            SELECT l.request_id FROM llm_request_keywords AS l
            JOIN keywords AS k ON k.id = l.keyword_id AND k.origin = 'imported'
            JOIN import_batches AS b ON b.run_id = k.run_id WHERE b.source_id = :source
            UNION
            SELECT l.request_id FROM llm_request_keywords AS l
            JOIN keyword_metrics AS m ON m.keyword_id = l.keyword_id
            JOIN evidence AS e ON e.id = m.evidence_id WHERE e.source_id = :source
            """,
            {"source": source_id},
        ).fetchall()
        return {row[0] for row in rows}

    # ---- deletion

    def add_batch(self, cause: str, reason: str, selection: str, requested_at: str) -> int:
        cursor = self._connection.execute(
            "INSERT INTO llm_deletion_batches (cause, reason, selection, requested_at)"
            " VALUES (?, ?, ?, ?)",
            (cause, reason, selection, requested_at),
        )
        assert cursor.lastrowid is not None  # noqa: S101
        return cursor.lastrowid

    def delete_content(self, request_id: int, batch_id: int, deleted_at: str) -> None:
        """The record first, then the text. The database refuses the other order."""
        self._connection.execute(
            "INSERT INTO llm_content_deletions (request_id, batch_id, deleted_at) VALUES (?, ?, ?)",
            (request_id, batch_id, deleted_at),
        )
        self._connection.execute(
            "DELETE FROM llm_request_content WHERE request_id = ?", (request_id,)
        )

    def batches_awaiting_cleanup(self) -> list[int]:
        rows = self._connection.execute(
            "SELECT b.id FROM llm_deletion_batches AS b WHERE NOT EXISTS"
            " (SELECT 1 FROM llm_deletion_cleanups AS k WHERE k.batch_id = b.id) ORDER BY b.id"
        ).fetchall()
        return [row[0] for row in rows]

    def add_cleanup(self, batch_id: int, completed_at: str) -> None:
        self._connection.execute(
            "INSERT INTO llm_deletion_cleanups (batch_id, completed_at)"
            " SELECT :batch, :at WHERE NOT EXISTS"
            " (SELECT 1 FROM llm_deletion_cleanups WHERE batch_id = :batch)",
            {"batch": batch_id, "at": completed_at},
        )
