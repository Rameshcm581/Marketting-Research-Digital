"""Helpers for keyword and import tests. All figures here are invented test values."""

from pathlib import Path
from typing import Any

from publishing_research.db.database import Database
from publishing_research.domain.imports import ImportSourceDetails
from publishing_research.domain.project import Project, ProjectCreate
from publishing_research.services.projects import ProjectService
from tests.factories import project_data

SAMPLES = Path(__file__).parent.parent / "data" / "samples"
SAMPLE_METRICS = SAMPLES / "sample_keyword_metrics.csv"
SAMPLE_TRENDS = SAMPLES / "sample_google_trends.csv"

METRICS_HEADER = "keyword,search_volume,country,period_start,period_end"
GOOD_ROW = "first,100,US,2025-01-01,2025-12-31"
TRENDS = """Category: All categories

Week,first: (United States),second: (United States)
2025-01-05,40,<1
2025-01-12,100,0
"""


def metrics_csv(*rows: str, header: str = METRICS_HEADER) -> str:
    return "\n".join([header, *(rows or (GOOD_ROW,))]) + "\n"


def write_file(tmp_path: Path, content: str | bytes, name: str = "data.csv") -> Path:
    path = tmp_path / name
    path.write_bytes(content.encode() if isinstance(content, str) else content)
    return path


def details(**overrides: Any) -> ImportSourceDetails:
    values: dict[str, Any] = {"title": "Test file", "collected_on": "2026-01-15", "country": "US"}
    return ImportSourceDetails.model_validate({**values, **overrides})


def make_project(database: Database, **overrides: Any) -> Project:
    return ProjectService(database).create(ProjectCreate.model_validate(project_data(**overrides)))


def dump(database: Database) -> dict[str, list[tuple[Any, ...]]]:
    """Every row of every table, to prove that nothing at all changed."""
    with database.transaction() as connection:
        tables = [
            row[0]
            for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table' ORDER BY name"
            )
        ]
        return {
            table: [tuple(row) for row in connection.execute(f"SELECT * FROM {table}")]
            for table in tables
        }
