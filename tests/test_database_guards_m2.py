"""Migration 0002 must enforce its rules even when application checks are skipped."""

import hashlib
import re
import shutil
from enum import StrEnum
from pathlib import Path
from typing import Any

import pytest

from publishing_research.db.database import Database
from publishing_research.db.migrator import MIGRATIONS_DIR, discover_migrations
from publishing_research.db.repositories.evidence import EvidenceRepository
from publishing_research.db.repositories.projects import ProjectRepository
from publishing_research.domain import enums
from publishing_research.domain.enums import SourceType
from publishing_research.domain.evidence import EvidenceCreate
from publishing_research.errors import DatabaseError
from publishing_research.services.evidence import EvidenceService
from publishing_research.services.projects import ProjectService
from publishing_research.services.samples import read_sample_file
from tests.conftest import SAMPLE_FILE
from tests.helpers import dump, make_project
from tests.test_database_guards import raw_evidence, raw_insert, raw_source

NOW = "2026-01-15T00:00:00+00:00"
CHECKSUM = "a" * 64
# SHA-256 of the released Milestone 1 migration. It must never change.
MIGRATION_0001_SHA256 = "c283985105e304cd9f06512217b56da37c825a62dea1090709e507c36b2ec897"


def execute(database: Database, sql: str, parameters: tuple[Any, ...] = ()) -> None:
    with database.transaction(write=True) as connection:
        connection.execute(sql, parameters)


def raw_run(**values: Any) -> dict[str, Any]:
    return {
        "project_id": 1,
        "agent": "keyword_metrics_import",
        "parameters": "{}",
        "status": "running",
        "started_at": NOW,
        **values,
    }


def raw_keyword(**values: Any) -> dict[str, Any]:
    return {
        "project_id": 1,
        "run_id": 1,
        "text": "k",
        "normalized_text": "k",
        "tier": "primary",
        "intent": "commercial",
        "origin": "user_entered",
        "created_at": NOW,
        **values,
    }


def raw_idea(**values: Any) -> dict[str, Any]:
    return {
        "project_id": 1,
        "run_id": 1,
        "idea_type": "related_product",
        "title": "t",
        "normalized_title": "t",
        "rationale": "r",
        "origin": "rule_generated",
        "created_at": NOW,
        **values,
    }


def raw_batch(**values: Any) -> dict[str, Any]:
    return {
        "project_id": 1,
        "run_id": 1,
        "source_id": 1,
        "import_type": "keyword_metrics",
        "file_name": "f.csv",
        "checksum": CHECKSUM,
        "data_rows": 1,
        "evidence_created": 1,
        "keywords_created": 0,
        "values_skipped": 0,
        "imported_at": NOW,
        **values,
    }


def volume(**values: Any) -> dict[str, Any]:
    return raw_evidence(
        **{
            "metric_name": "search_volume",
            "metric_value": 10,
            "metric_unit": "searches_per_month",
            **values,
        }
    )


def link(**values: Any) -> dict[str, Any]:
    return {
        "keyword_id": 1,
        "evidence_id": 1,
        "metric_kind": "search_volume",
        "created_at": NOW,
        **values,
    }


@pytest.fixture
def world(database: Database) -> Database:
    """Two projects, each with a running run, a source and a keyword."""
    for project_id, name in ((1, "One"), (2, "Two")):
        make_project(database, name=name)
        raw_insert(database, "research_runs", raw_run(project_id=project_id))
        raw_insert(
            database,
            "sources",
            raw_source(
                project_id=project_id,
                source_type="data_provider",
                url=None,
                reference="licence",
            ),
        )
        raw_insert(database, "keywords", raw_keyword(project_id=project_id, run_id=project_id))
    return database


def test_a_valid_link_is_accepted(world: Database) -> None:
    # Guards the rejection tests below against failing for an unrelated reason.
    raw_insert(world, "evidence", volume())
    raw_insert(world, "keyword_metrics", link())
    raw_insert(world, "keyword_ideas", raw_idea())
    raw_insert(world, "import_batches", raw_batch())


@pytest.mark.parametrize(
    "bad",
    [
        {"metric_name": None, "metric_value": None, "metric_unit": None},
        {"metric_name": "other"},
        {"metric_unit": "clicks"},
        {"metric_value": -1},
        {"metric_value": 1.5},
        {"source_id": 2},  # another project's source
    ],
)
def test_invalid_search_volume_links_are_refused(world: Database, bad: dict[str, Any]) -> None:
    raw_insert(world, "evidence", volume(**bad))
    with pytest.raises(DatabaseError, match="not a valid sourced measurement"):
        raw_insert(world, "keyword_metrics", link())


@pytest.mark.parametrize(
    "source",
    [
        {"source_type": "survey"},
        {"source_type": "user_observation"},
        {"source_type": "customer_feedback"},
    ],
)
def test_sources_that_cannot_measure_volume(world: Database, source: dict[str, str]) -> None:
    raw_insert(world, "sources", raw_source(url=None, reference="r", **source))
    raw_insert(world, "evidence", volume(source_id=3))
    with pytest.raises(DatabaseError, match="not a valid sourced measurement"):
        raw_insert(world, "keyword_metrics", link())


@pytest.mark.parametrize("kind", ["search_volume", "relative_interest"])
def test_kind_must_match_the_source(world: Database, kind: str) -> None:
    """Relative interest needs a Trends source; Trends can never give volume."""
    if kind == "relative_interest":
        raw_insert(
            world,
            "evidence",
            volume(metric_name=kind, metric_unit="index_0_100", metric_value=5),
        )
    else:
        raw_insert(
            world,
            "sources",
            raw_source(source_type="google_trends_export", url=None, reference="r"),
        )
        # The evidence trigger already refuses volume here.
        with pytest.raises(DatabaseError, match="relative_interest"):
            raw_insert(world, "evidence", volume(source_id=3))
        return
    with pytest.raises(DatabaseError, match="not a valid sourced measurement"):
        raw_insert(world, "keyword_metrics", link(metric_kind=kind))


@pytest.mark.parametrize("target", ["evidence_id", "source_id"])
def test_retracted_records_cannot_be_linked(world: Database, target: str) -> None:
    raw_insert(world, "evidence", volume())
    raw_insert(world, "retractions", {target: 1, "reason": "r", "retracted_at": NOW})
    with pytest.raises(DatabaseError, match="not a valid sourced measurement"):
        raw_insert(world, "keyword_metrics", link())


def test_one_measurement_supports_only_one_keyword(world: Database) -> None:
    raw_insert(world, "keywords", raw_keyword(text="two", normalized_text="two"))
    raw_insert(world, "evidence", volume())
    raw_insert(world, "keyword_metrics", link())
    with pytest.raises(DatabaseError, match="UNIQUE"):
        raw_insert(world, "keyword_metrics", link(keyword_id=3))


def test_a_metric_needs_evidence(world: Database) -> None:
    for evidence_id in (None, 999):
        with pytest.raises(DatabaseError):
            raw_insert(world, "keyword_metrics", link(evidence_id=evidence_id))


@pytest.mark.parametrize(
    ("table", "row"),
    [
        ("keywords", raw_keyword(run_id=2, normalized_text="x")),
        ("keyword_ideas", raw_idea(run_id=2)),
        ("import_batches", raw_batch(run_id=2)),
        ("import_batches", raw_batch(source_id=2)),
        ("import_batches", raw_batch(import_type="google_trends")),  # wrong kind of run
    ],
)
def test_nothing_can_span_two_projects(world: Database, table: str, row: dict[str, Any]) -> None:
    before = dump(world)
    with pytest.raises(DatabaseError, match="same project"):
        raw_insert(world, table, row)
    assert dump(world) == before


@pytest.mark.parametrize(
    ("table", "row"),
    [
        ("keywords", raw_keyword(normalized_text="new")),
        ("keyword_ideas", raw_idea()),
    ],
)
def test_nothing_can_be_added_to_a_finished_run(
    world: Database, table: str, row: dict[str, Any]
) -> None:
    execute(
        world,
        "UPDATE research_runs SET status = 'completed', finished_at = ? WHERE id = 1",
        (NOW,),
    )
    with pytest.raises(DatabaseError, match="running run"):
        raw_insert(world, table, row)


@pytest.mark.parametrize(
    ("table", "row"),
    [
        ("research_runs", raw_run(agent="llm")),
        ("research_runs", raw_run(parameters="not json")),
        ("research_runs", raw_run(status="completed")),  # finished without a time
        ("research_runs", raw_run(project_id=99)),
        ("keywords", raw_keyword(normalized_text="n", origin="rule_generated", tier=None)),
        ("keywords", raw_keyword(normalized_text="n", origin="guessed")),
        ("keywords", raw_keyword(normalized_text="n", tier="head")),
        ("keywords", raw_keyword(normalized_text="n", intent="unknown")),
        ("keywords", raw_keyword()),  # duplicate in the same project
        ("keyword_ideas", raw_idea(occasion="Easter")),
        ("keyword_ideas", raw_idea(idea_type="seasonal_opportunity")),
        ("keyword_ideas", raw_idea(origin="user_entered")),
        ("import_batches", raw_batch(checksum="A" * 64)),
        ("import_batches", raw_batch(checksum="a" * 63)),
        ("import_batches", raw_batch(data_rows=0)),
        ("import_batches", raw_batch(evidence_created=0)),
        ("retractions", {"reason": "r", "retracted_at": NOW}),
        ("retractions", {"source_id": 1, "evidence_id": 1, "reason": "r", "retracted_at": NOW}),
        ("retractions", {"source_id": 1, "reason": " \n ", "retracted_at": NOW}),
        ("retractions", {"source_id": 99, "reason": "r", "retracted_at": NOW}),
    ],
)
def test_constraints(world: Database, table: str, row: dict[str, Any]) -> None:
    raw_insert(world, "evidence", volume())
    with pytest.raises(DatabaseError):
        raw_insert(world, table, row)


@pytest.fixture
def history(world: Database) -> Database:
    """One row in every append-only table of migration 0002."""
    raw_insert(world, "evidence", volume())
    raw_insert(world, "evidence", volume())
    raw_insert(world, "keyword_metrics", link())
    raw_insert(world, "keyword_ideas", raw_idea())
    raw_insert(world, "import_batches", raw_batch())
    raw_insert(world, "retractions", {"evidence_id": 2, "reason": "r", "retracted_at": NOW})
    return world


APPEND_ONLY = {
    "keywords": "text",
    "keyword_metrics": "created_at",
    "keyword_ideas": "title",
    "import_batches": "file_name",
    "retractions": "reason",
}


@pytest.mark.parametrize("table", list(APPEND_ONLY))
@pytest.mark.parametrize("action", ["update", "delete", "replace"])
def test_history_is_append_only(history: Database, table: str, action: str) -> None:
    sql = {
        "update": f"UPDATE {table} SET {APPEND_ONLY[table]} = 'changed'",
        "delete": f"DELETE FROM {table}",
        "replace": f"INSERT OR REPLACE INTO {table} SELECT * FROM {table} WHERE id = 1",
    }[action]
    before = dump(history)
    with pytest.raises(DatabaseError):
        execute(history, sql)
    assert dump(history) == before


def test_runs_can_be_finished_once_and_not_rewritten(world: Database) -> None:
    for sql in (
        "UPDATE research_runs SET parameters = '{\"x\":1}' WHERE id = 1",
        "UPDATE research_runs SET project_id = 2, status = 'completed',"
        " finished_at = 'now' WHERE id = 1",
        "DELETE FROM research_runs",
    ):
        with pytest.raises(DatabaseError):
            execute(world, sql)
    finish = "UPDATE research_runs SET status = 'completed', finished_at = 'now' WHERE id = 1"
    execute(world, finish)
    with pytest.raises(DatabaseError, match="finished once"):
        execute(world, finish)


@pytest.mark.parametrize(
    ("column", "enum"),
    [
        ("agent", enums.ResearchAgent),
        ("status", enums.RunStatus),
        ("import_type", enums.ImportType),
        ("tier", enums.KeywordTier),
        ("intent", enums.SearchIntent),
        ("origin", enums.KeywordOrigin),
        ("metric_kind", enums.MetricKind),
        ("idea_type", enums.IdeaType),
    ],
)
def test_sql_checks_match_python_enums(column: str, enum: type[StrEnum]) -> None:
    sql = (MIGRATIONS_DIR / "0002_keyword_research.sql").read_text(encoding="utf-8")
    match = re.search(rf"CHECK \({column} IN \(([^)]*)\)", sql)
    assert match is not None
    assert set(re.findall(r"'([^']+)'", match[1])) == {member.value for member in enum}


def test_volume_source_types_match_the_trigger() -> None:
    from publishing_research.domain.metrics import SEARCH_VOLUME_SOURCE_TYPES

    sql = (MIGRATIONS_DIR / "0002_keyword_research.sql").read_text(encoding="utf-8")
    match = re.search(r"s\.source_type IN \(([^)]*)\)", sql)
    assert match is not None
    found = {SourceType(v) for v in re.findall(r"'([^']+)'", match[1])}
    assert found == set(SEARCH_VOLUME_SOURCE_TYPES)


def test_migration_0001_is_unchanged() -> None:
    content = (MIGRATIONS_DIR / "0001_foundation.sql").read_bytes()
    assert hashlib.sha256(content).hexdigest() == MIGRATION_0001_SHA256
    assert discover_migrations()[0].checksum == MIGRATION_0001_SHA256


def test_upgrading_a_milestone_1_database_keeps_every_row(tmp_path: Path) -> None:
    only_first = tmp_path / "m1"
    only_first.mkdir()
    shutil.copy(MIGRATIONS_DIR / "0001_foundation.sql", only_first)
    path = tmp_path / "upgrade.db"
    old = Database(path, only_first)
    old.migrate()
    # Rows written while the schema is still at version 1.
    sample = read_sample_file(SAMPLE_FILE)
    with old.transaction(write=True) as connection:
        for entry in sample.projects:
            project = ProjectRepository(connection).add(entry.project, is_sample=True)
            repository = EvidenceRepository(connection)
            for item in entry.sources:
                source = repository.add_source(project.id, item.source)
                for values in item.evidence:
                    data = EvidenceCreate.model_validate({**values, "source_id": source.id})
                    repository.add_evidence(
                        data.model_copy(update={"country": data.country or source.country})
                    )
    before = dump(old)
    assert len(before["evidence"]) == 4

    new = Database(path)
    with pytest.raises(DatabaseError, match="not up to date"):
        new.check_ready()
    assert new.migrate() == [2, 3, 4, 5, 6, 7]
    new.check_ready()

    after = dump(new)
    for table, rows in before.items():
        if table not in ("schema_migrations", "sqlite_sequence"):
            assert after[table] == rows, table
    assert ProjectService(new).get(1).is_sample
    assert len(EvidenceService(new).list_evidence_records(1)) == 3
    assert all(r.is_active for r in EvidenceService(new).list_evidence_records(1))
    with new.transaction() as connection:
        assert connection.execute("PRAGMA foreign_key_check").fetchall() == []
        assert connection.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
