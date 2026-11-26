import json
import sqlite3
from datetime import UTC, datetime
from typing import Any

from publishing_research.db.repositories import insert_row, to_model
from publishing_research.domain.enums import ResearchAgent, RunStatus
from publishing_research.domain.run import ResearchRun


class RunRepository:
    def __init__(self, connection: sqlite3.Connection) -> None:
        self._connection = connection

    def start(self, project_id: int, agent: ResearchAgent, parameters: dict[str, Any]) -> int:
        values = {
            "project_id": project_id,
            "agent": agent.value,
            "parameters": json.dumps(parameters, sort_keys=True),
            "status": RunStatus.RUNNING.value,
        }
        return insert_row(self._connection, "research_runs", values, timestamp_column="started_at")

    def complete(self, run_id: int) -> None:
        self._connection.execute(
            "UPDATE research_runs SET status = ?, finished_at = ? WHERE id = ?",
            (RunStatus.COMPLETED.value, datetime.now(UTC).isoformat(), run_id),
        )

    def list_for_project(self, project_id: int) -> list[ResearchRun]:
        rows = self._connection.execute(
            "SELECT * FROM research_runs WHERE project_id = ? ORDER BY id", (project_id,)
        ).fetchall()
        return [to_model(ResearchRun, row) for row in rows]
