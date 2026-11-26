import sqlite3
from datetime import UTC, datetime

from publishing_research.db.repositories import to_model
from publishing_research.domain.enums import ProjectStatus
from publishing_research.domain.project import Project, ProjectCreate
from publishing_research.errors import DuplicateError


class ProjectRepository:
    def __init__(self, connection: sqlite3.Connection) -> None:
        self._connection = connection

    def add(self, data: ProjectCreate, *, is_sample: bool = False) -> Project:
        values = data.model_dump(mode="json", exclude={"research_keywords"})
        now = datetime.now(UTC).isoformat()
        try:
            cursor = self._connection.execute(
                """
                INSERT INTO research_projects (
                    name, category, niche, target_audience, target_country, language,
                    product_format, is_sample, created_at, updated_at)
                VALUES (
                    :name, :category, :niche, :target_audience, :target_country, :language,
                    :product_format, :is_sample, :now, :now)
                """,
                {**values, "is_sample": int(is_sample), "now": now},
            )
        except sqlite3.IntegrityError as exc:
            if "research_projects.name" in str(exc):
                raise DuplicateError(f"A project named '{data.name}' already exists") from exc
            raise
        project_id = cursor.lastrowid
        assert project_id is not None  # noqa: S101 - always set after a successful insert
        self._connection.executemany(
            "INSERT INTO project_seed_keywords (project_id, position, keyword) VALUES (?, ?, ?)",
            [(project_id, position, word) for position, word in enumerate(data.research_keywords)],
        )
        project = self.get(project_id)
        assert project is not None  # noqa: S101
        return project

    def get(self, project_id: int) -> Project | None:
        row = self._connection.execute(
            "SELECT * FROM research_projects WHERE id = ?", (project_id,)
        ).fetchone()
        return None if row is None else self._load(row)

    def find_by_name(self, name: str) -> Project | None:
        row = self._connection.execute(
            "SELECT * FROM research_projects WHERE name = ?", (name,)
        ).fetchone()
        return None if row is None else self._load(row)

    def list_all(self, *, include_archived: bool = False) -> list[Project]:
        rows = self._connection.execute(
            "SELECT * FROM research_projects WHERE ? OR status = 'active' ORDER BY id",
            (int(include_archived),),
        ).fetchall()
        return [self._load(row) for row in rows]

    def set_status(self, project_id: int, status: ProjectStatus) -> None:
        self._connection.execute(
            "UPDATE research_projects SET status = ?, updated_at = ? WHERE id = ?",
            (status.value, datetime.now(UTC).isoformat(), project_id),
        )

    def _load(self, row: sqlite3.Row) -> Project:
        keywords = self._connection.execute(
            "SELECT keyword FROM project_seed_keywords WHERE project_id = ? ORDER BY position",
            (row["id"],),
        ).fetchall()
        return to_model(Project, row, research_keywords=tuple(k["keyword"] for k in keywords))
