import sqlite3
from typing import NamedTuple

from publishing_research.db.repositories import insert_row, to_model
from publishing_research.domain.enums import IdeaType, MetricKind
from publishing_research.domain.keyword import (
    IdeaCreate,
    Keyword,
    KeywordCreate,
    KeywordIdea,
    keyword_key,
)


class MetricLink(NamedTuple):
    id: int
    keyword_id: int
    evidence_id: int
    metric_kind: MetricKind


class KeywordRepository:
    """Keywords, their metric links and ideas. All are append-only."""

    def __init__(self, connection: sqlite3.Connection) -> None:
        self._connection = connection

    def add(self, project_id: int, run_id: int, data: KeywordCreate) -> int:
        values = data.model_dump(mode="json")
        values |= {
            "project_id": project_id,
            "run_id": run_id,
            "normalized_text": keyword_key(data.text),
        }
        return insert_row(self._connection, "keywords", values)

    def ids_by_key(self, project_id: int) -> dict[str, int]:
        rows = self._connection.execute(
            "SELECT normalized_text, id FROM keywords WHERE project_id = ?", (project_id,)
        ).fetchall()
        return {row["normalized_text"]: row["id"] for row in rows}

    def get(self, keyword_id: int) -> Keyword | None:
        row = self._connection.execute(
            "SELECT * FROM keywords WHERE id = ?", (keyword_id,)
        ).fetchone()
        return None if row is None else to_model(Keyword, row)

    def list_for_project(self, project_id: int) -> list[Keyword]:
        rows = self._connection.execute(
            "SELECT * FROM keywords WHERE project_id = ? ORDER BY id", (project_id,)
        ).fetchall()
        return [to_model(Keyword, row) for row in rows]

    def add_metric(self, keyword_id: int, evidence_id: int, kind: MetricKind) -> int:
        values = {"keyword_id": keyword_id, "evidence_id": evidence_id, "metric_kind": kind.value}
        return insert_row(self._connection, "keyword_metrics", values)

    def metric_links(self, project_id: int) -> list[MetricLink]:
        rows = self._connection.execute(
            """
            SELECT m.id, m.keyword_id, m.evidence_id, m.metric_kind
            FROM keyword_metrics AS m
            JOIN keywords AS k ON k.id = m.keyword_id
            WHERE k.project_id = ?
            ORDER BY m.id
            """,
            (project_id,),
        ).fetchall()
        return [
            MetricLink(r["id"], r["keyword_id"], r["evidence_id"], MetricKind(r["metric_kind"]))
            for r in rows
        ]

    def add_idea(self, project_id: int, run_id: int, data: IdeaCreate) -> int:
        values = data.model_dump(mode="json")
        values["months"] = ",".join(map(str, data.months)) if data.months else None
        values |= {
            "project_id": project_id,
            "run_id": run_id,
            "normalized_title": keyword_key(data.title),
        }
        return insert_row(self._connection, "keyword_ideas", values)

    def idea_keys(self, project_id: int) -> set[tuple[IdeaType, str]]:
        rows = self._connection.execute(
            "SELECT idea_type, normalized_title FROM keyword_ideas WHERE project_id = ?",
            (project_id,),
        ).fetchall()
        return {(IdeaType(row["idea_type"]), row["normalized_title"]) for row in rows}

    def list_ideas(self, project_id: int) -> list[KeywordIdea]:
        rows = self._connection.execute(
            """
            SELECT id, project_id, run_id, idea_type, title, rationale, origin,
                   occasion, months, country, created_at
            FROM keyword_ideas WHERE project_id = ? ORDER BY id
            """,
            (project_id,),
        ).fetchall()
        return [to_model(KeywordIdea, row) for row in rows]
