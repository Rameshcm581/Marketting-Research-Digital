"""The database must enforce key rules even when application validation is skipped."""

import re
import sqlite3
from enum import StrEnum
from pathlib import Path
from typing import Any

import pytest

from publishing_research.db.database import Database
from publishing_research.db.migrator import MIGRATIONS_DIR
from publishing_research.domain import enums
from publishing_research.domain.evidence import EvidenceCreate, Source
from publishing_research.errors import DatabaseError
from publishing_research.services.evidence import EvidenceService
from tests.factories import evidence_data

NOW = "2026-01-15T00:00:00+00:00"


def raw_insert(database: Database, table: str, values: dict[str, Any]) -> None:
    columns = ", ".join(values)
    marks = ", ".join("?" for _ in values)
    with database.transaction(write=True) as connection:
        connection.execute(
            f"INSERT INTO {table} ({columns}) VALUES ({marks})", tuple(values.values())
        )


def raw_source(**overrides: Any) -> dict[str, Any]:
    return {
        "project_id": 1,
        "source_type": "web_page",
        "title": "t",
        "url": "https://example.com",
        "collected_on": "2026-01-15",
        "country": "US",
        "collection_method": "manual_entry",
        "created_at": NOW,
        **overrides,
    }


def raw_evidence(**overrides: Any) -> dict[str, Any]:
    return {
        "source_id": 1,
        "classification": "observed",
        "excerpt": "x",
        "country": "US",
        "created_at": NOW,
        **overrides,
    }


def test_raw_valid_rows_are_accepted(database: Database, source: Source) -> None:
    # Guards the negative tests below against failing for an unrelated reason.
    raw_insert(database, "sources", raw_source())
    raw_insert(database, "evidence", raw_evidence())


def test_llm_permission_defaults_to_unknown(database: Database, source: Source) -> None:
    raw_insert(database, "sources", raw_source())
    with database.transaction() as connection:
        row = connection.execute("SELECT llm_use_permission FROM sources WHERE id = 2").fetchone()
    assert row[0] == "unknown"


@pytest.mark.parametrize(
    "overrides",
    [
        {"url": None},
        {"url": None, "reference": "note"},  # web_page without url
        {"url": "ftp://example.com"},
        {"source_type": "survey", "url": None, "reference": "  "},
        {"collected_on": None},
        {"collected_on": "2026-02-30"},
        {"collected_on": "yesterday"},
        {"country": None},
        {"country": "usa"},
        {"project_id": 999},
        {"llm_use_permission": "allowed"},
        {"llm_use_permission": "allowed", "llm_permission_basis": " "},
        {
            "llm_use_permission": "allowed",
            "llm_permission_basis": "basis",
            "is_marketplace_content": 1,
        },
        {"is_synthetic": 1, "collection_method": "sample_data"},  # real project
        {"is_synthetic": 1},
    ],
)
def test_database_rejects_bad_sources(
    database: Database, source: Source, overrides: dict[str, Any]
) -> None:
    with pytest.raises(DatabaseError):
        raw_insert(database, "sources", raw_source(**overrides))


@pytest.mark.parametrize(
    "overrides",
    [
        {"source_id": None},
        {"source_id": 999},
        {"classification": "assumption"},
        {"classification": "estimate"},
        {"classification": "estimate", "method_note": " "},
        {"excerpt": " \n "},
        {"metric_name": "price"},
        {"metric_value": 1.0},
        {"metric_name": "p", "metric_value": float("inf"), "metric_unit": "u"},
        {"metric_name": "p", "metric_value": float("nan"), "metric_unit": "u"},
        {"period_start": "2026-02-01", "period_end": "2026-01-01"},
        {"period_start": "soon"},
    ],
)
def test_database_rejects_bad_evidence(
    database: Database, source: Source, overrides: dict[str, Any]
) -> None:
    with pytest.raises(DatabaseError):
        raw_insert(database, "evidence", raw_evidence(**overrides))


@pytest.mark.parametrize(
    "statement",
    [
        "UPDATE sources SET title = 'changed'",
        "DELETE FROM sources",
        "UPDATE evidence SET excerpt = 'changed'",
        "DELETE FROM evidence",
        "INSERT OR REPLACE INTO evidence"
        " (id, source_id, classification, excerpt, country, created_at)"
        " VALUES (1, 1, 'observed', 'changed', 'US', 'now')",
        "INSERT OR REPLACE INTO sources"
        " (id, project_id, source_type, title, url, collected_on, country,"
        "  collection_method, created_at)"
        " VALUES (1, 1, 'web_page', 'changed', 'https://example.com', '2026-01-15', 'US',"
        "  'manual_entry', 'now')",
        "DELETE FROM research_projects",
        "UPDATE research_projects SET is_sample = 1",
    ],
)
def test_history_cannot_be_rewritten(
    database: Database, evidence: EvidenceService, source: Source, statement: str
) -> None:
    original = evidence.add_evidence(EvidenceCreate.model_validate(evidence_data(source.id)))
    with pytest.raises(DatabaseError), database.transaction(write=True) as connection:
        connection.execute(statement)
    assert evidence.get_source(source.id) == source
    assert evidence.get_evidence(original.id) == original


@pytest.mark.parametrize(
    ("column", "enum"),
    [
        ("category", enums.ProductCategory),
        ("product_format", enums.ProductFormat),
        ("status", enums.ProjectStatus),
        ("source_type", enums.SourceType),
        ("collection_method", enums.CollectionMethod),
        ("llm_use_permission", enums.LlmUsePermission),
        ("classification", enums.EvidenceClassification),
    ],
)
def test_sql_checks_match_python_enums(column: str, enum: type[StrEnum]) -> None:
    sql = (Path(MIGRATIONS_DIR) / "0001_foundation.sql").read_text(encoding="utf-8")
    match = re.search(rf"CHECK \({column} IN \(([^)]*)\)", sql)
    assert match is not None
    assert set(re.findall(r"'([^']+)'", match[1])) == {member.value for member in enum}


def test_invalid_stored_record_is_reported_as_a_database_error(
    database: Database, evidence: EvidenceService, source: Source
) -> None:
    raw_insert(database, "sources", raw_source(country="ZZ"))
    with pytest.raises(DatabaseError, match="invalid"):
        evidence.get_source(2)


def test_database_errors_are_wrapped(tmp_path: Path) -> None:
    garbage = tmp_path / "garbage.db"
    garbage.write_bytes(b"this is not a database" * 100)
    with pytest.raises(DatabaseError):
        Database(garbage).migrate()
    with pytest.raises(DatabaseError, match="Cannot open"):
        Database(tmp_path).migrate()  # a directory


def test_failed_unit_of_work_is_rolled_back(database: Database, source: Source) -> None:
    def fail_after_insert() -> None:
        with database.transaction(write=True) as connection:
            connection.execute(
                "INSERT INTO evidence (source_id, classification, excerpt, country, created_at)"
                " VALUES (1, 'observed', 'x', 'US', 'now')"
            )
            raise RuntimeError("boom")

    with pytest.raises(RuntimeError):
        fail_after_insert()
    with database.transaction() as connection:
        assert connection.execute("SELECT count(*) FROM evidence").fetchone()[0] == 0


def test_foreign_keys_are_enabled(database: Database) -> None:
    with database.transaction() as connection:
        assert connection.execute("PRAGMA foreign_keys").fetchone()[0] == 1
        assert connection.execute("PRAGMA recursive_triggers").fetchone()[0] == 1
        assert isinstance(connection, sqlite3.Connection)
