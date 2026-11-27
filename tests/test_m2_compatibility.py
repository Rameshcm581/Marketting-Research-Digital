"""A database written under migrations 0001 and 0002, then upgraded to 0003.

Import runs saved before hardening carry no provenance. These tests recreate that
shape on the earlier schema, then check that upgrading changes no row and that the
new checks still see the old data.
"""

import shutil
from pathlib import Path
from typing import Any

import pytest

from publishing_research.db.database import Database
from publishing_research.db.migrator import MIGRATIONS_DIR
from publishing_research.db.repositories.runs import RunRepository
from publishing_research.domain.enums import MetricKind, ResearchAgent, SourceType
from publishing_research.domain.keyword import SupportStatus
from publishing_research.domain.retraction import RetractionCreate
from publishing_research.errors import DatabaseError, DuplicateError, InputError
from publishing_research.services import imports as imports_module
from publishing_research.services.evidence import EvidenceService
from publishing_research.services.imports import ImportService
from publishing_research.services.keywords import KeywordService
from publishing_research.services.samples import load_samples
from tests.conftest import SAMPLE_FILE
from tests.helpers import METRICS_HEADER, details, dump, make_project, metrics_csv, write_file

REAL, SAMPLE = 4, 1  # sample projects load first as 1 to 3
M2_KEYS = ("file_name", "checksum", "country", "source_type")
FULL = f"{METRICS_HEADER},classification,method_note"
OLD_VOLUMES = metrics_csv(
    "old phrase,500,US,2025-01-01,2025-12-31,estimate,Provider model",
    "old zero,0,US,2025-01-01,2025-12-31,reported,",
    header=FULL,
)
OLD_TRENDS = "Week,old term: (United States)\n2025-01-05,40\n2025-01-12,<1\n2025-01-19,100\n"
OLD_NAMED = metrics_csv("named phrase,7,US,2025-01-01,2025-12-31")
OLD_SAMPLE = metrics_csv("tried in a sample,8,US,2025-01-01,2025-12-31")


def volumes(
    database: Database, project: int, path: Path, *, confirm: bool = False, **source: Any
) -> Any:
    return ImportService(database).import_keyword_metrics(
        project,
        path,
        source_type=SourceType.DATA_PROVIDER,
        details=details(**source),
        confirm_sample_history=confirm,
    )


def trends(database: Database, project: int, path: Path, **extra: Any) -> Any:
    return ImportService(database).import_google_trends(project, path, details=details(), **extra)


@pytest.fixture
def upgraded(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Database, Any, Any]:
    """(database after upgrade, every row before it, keyword records before it)."""
    earlier = tmp_path / "m2-migrations"
    earlier.mkdir()
    for name in ("0001_foundation.sql", "0002_keyword_research.sql"):
        shutil.copy(MIGRATIONS_DIR / name, earlier)
    path = tmp_path / "m2.db"
    old = Database(path, earlier)
    assert old.migrate() == [1, 2]
    load_samples(old, SAMPLE_FILE)
    assert make_project(old, name="Real one").id == REAL

    start = RunRepository.start

    def start_as_m2_did(
        self: RunRepository, project_id: int, agent: ResearchAgent, parameters: dict[str, Any]
    ) -> int:
        return start(self, project_id, agent, {k: parameters[k] for k in M2_KEYS})

    with monkeypatch.context() as as_m2:
        as_m2.setattr(RunRepository, "start", start_as_m2_did)
        volumes(old, REAL, write_file(tmp_path, OLD_VOLUMES, "old-volumes.csv"))
        trends(old, REAL, write_file(tmp_path, OLD_TRENDS, "old-trends.csv"))
        sample_file = write_file(tmp_path, OLD_SAMPLE, "old-sample.csv")
        # Milestone 2 asked for no confirmation; the current service needs it to write this.
        volumes(old, SAMPLE, sample_file, confirm=True)
        # Milestone 2 did not check titles for Google Trends wording.
        as_m2.setattr(imports_module, "_reject_trends_wording", lambda *_: None)
        volumes(old, REAL, write_file(tmp_path, OLD_NAMED, "old-named.csv"), title="Google Trends")

    rows = dump(old)
    assert all('"content_fingerprint"' not in str(run) for run in rows["research_runs"])
    keywords = KeywordService(old).list_keywords(REAL)

    new = Database(path)
    with pytest.raises(DatabaseError, match="not up to date"):
        new.check_ready()
    assert new.migrate() == [3, 4, 5, 6, 7]
    new.check_ready()
    return new, rows, keywords


def test_upgrade_changes_no_existing_row_or_support_status(upgraded: Any) -> None:
    database, before, keywords = upgraded
    after = dump(database)
    added = after.keys() - before.keys()
    assert added == {
        "sample_history_overrides",  # 0004
        "llm_evidence_grants", "llm_grant_revocations", "llm_requests",  # 0005
        "llm_request_evidence", "llm_request_keywords", "llm_request_outcomes",
        "llm_source_revocations",  # 0006
        "llm_request_content", "llm_request_retention", "llm_request_events",  # 0007
        "llm_deletion_batches", "llm_content_deletions", "llm_deletion_cleanups",
    }  # fmt: skip
    assert all(after[table] == [] for table in added)
    for table, rows in before.items():
        if table not in ("schema_migrations", "sqlite_sequence"):
            assert after[table] == rows, table
    assert KeywordService(database).list_keywords(REAL) == keywords
    # The older record naming Google Trends is not re-judged.
    named = next(r for r in keywords if r.keyword.text == "named phrase")
    assert named.status is SupportStatus.SUPPORTED
    with database.transaction() as connection:
        assert connection.execute("PRAGMA foreign_key_check").fetchall() == []
        assert connection.execute("PRAGMA integrity_check").fetchone()[0] == "ok"


def test_0003_adds_only_triggers(tmp_path: Path) -> None:
    def schema(database: Database) -> set[tuple[str, str, str]]:
        with database.transaction() as connection:
            rows = connection.execute("SELECT type, name, coalesce(sql, '') FROM sqlite_master")
            return {(r[0], r[1], r[2]) for r in rows}

    earlier = tmp_path / "scripts"
    earlier.mkdir()
    for name in ("0001_foundation.sql", "0002_keyword_research.sql"):
        shutil.copy(MIGRATIONS_DIR / name, earlier)
    old = Database(tmp_path / "s.db", earlier)
    old.migrate()
    before = schema(old)
    shutil.copy(MIGRATIONS_DIR / "0003_import_provenance.sql", earlier)
    Database(tmp_path / "s.db", earlier).migrate()
    after = schema(Database(tmp_path / "s.db", earlier))
    assert before <= after
    assert {kind for kind, _, _ in after - before} == {"trigger"}
    assert len(after - before) == 5


def test_older_imports_are_listed_without_invented_provenance(upgraded: Any) -> None:
    database, _, _ = upgraded
    records = ImportService(database).list_imports(REAL)
    assert [r.provenance for r in records] == [None, None, None]
    assert [r.metric_type for r in records] == [
        MetricKind.SEARCH_VOLUME,
        MetricKind.RELATIVE_INTEREST,
        MetricKind.SEARCH_VOLUME,
    ]


@pytest.mark.parametrize("kind", ["volumes", "trends"])
def test_resaved_older_files_are_detected(upgraded: Any, tmp_path: Path, kind: str) -> None:
    database, _, _ = upgraded
    importer, content = (volumes, OLD_VOLUMES) if kind == "volumes" else (trends, OLD_TRENDS)
    path = write_file(tmp_path, content.replace("\n", "\r\n"), "resaved.csv")
    before = dump(database)
    with pytest.raises(DuplicateError, match="same data"):
        importer(database, REAL, path)
    assert dump(database) == before


@pytest.mark.parametrize(
    ("kind", "old", "new"),
    [
        ("volumes", ",500,", ",501,"),
        ("trends", "40\n", "41\n"),
        ("trends", "2025-01-12,<1\n", "2025-01-12,0\n"),
        ("trends", "2025-01-12,<1\n", ""),
    ],
)
def test_changed_older_data_is_not_a_duplicate(
    upgraded: Any, tmp_path: Path, kind: str, old: str, new: str
) -> None:
    database, _, _ = upgraded
    importer, content = (volumes, OLD_VOLUMES) if kind == "volumes" else (trends, OLD_TRENDS)
    assert old in content
    importer(database, REAL, write_file(tmp_path, content.replace(old, new), "changed.csv"))


@pytest.mark.parametrize("kind", ["volumes", "trends"])
def test_older_imports_do_not_block_another_project(
    upgraded: Any, tmp_path: Path, kind: str
) -> None:
    database, _, _ = upgraded
    other = make_project(database, name="Real two").id
    importer, content = (volumes, OLD_VOLUMES) if kind == "volumes" else (trends, OLD_TRENDS)
    path = write_file(tmp_path, content.replace("\n", "\r\n"), "resaved.csv")
    summary = importer(database, other, path)
    assert summary.provenance.same_content_as == ()
    assert not any("same figures" in note for note in summary.notes)


def test_older_labels_are_compared_too(upgraded: Any, tmp_path: Path) -> None:
    database, _, _ = upgraded
    path = write_file(tmp_path, OLD_VOLUMES.replace("Provider model", "Revised"), "c.csv")
    summary = volumes(database, REAL, path)
    assert any("Batch 1 holds the same figures" in note for note in summary.notes)


def test_older_trends_comparison_cannot_place_unstored_cells(upgraded: Any, tmp_path: Path) -> None:
    """A documented limit: "<1" was never stored, so only its count can be compared."""
    database, _, _ = upgraded
    moved = "Week,old term: (United States)\n2025-01-05,40\n2025-01-19,100\n2025-01-26,<1\n"
    path = write_file(tmp_path, moved, "moved.csv")
    with pytest.raises(DuplicateError):
        trends(database, REAL, path)
    trends(database, REAL, path, same_content_reason="different weeks were below 1")


def test_retracted_older_imports_do_not_block(upgraded: Any, tmp_path: Path) -> None:
    database, _, _ = upgraded
    source = ImportService(database).list_imports(REAL)[0].batch.source_id
    EvidenceService(database).retract_source(source, RetractionCreate(reason="redo"))
    path = write_file(tmp_path, OLD_VOLUMES.replace("\n", "\r\n"), "resaved.csv")
    assert volumes(database, REAL, path).provenance.same_content_as == ()


def test_older_sample_imports_still_mark_figures_as_synthetic(
    upgraded: Any, tmp_path: Path
) -> None:
    database, _, _ = upgraded
    path = write_file(tmp_path, OLD_SAMPLE.replace("\n", "\r\n"), "resaved.csv")
    before = dump(database)
    with pytest.raises(InputError, match="imported into sample project 1"):
        volumes(database, REAL, path)
    assert dump(database) == before


def test_new_rules_apply_to_new_rows_after_upgrade(upgraded: Any, tmp_path: Path) -> None:
    database, _, _ = upgraded
    path = write_file(tmp_path, metrics_csv("fresh,9,US,2025-01-01,2025-12-31"), "f.csv")
    with pytest.raises(InputError, match="mentions Google Trends"):
        volumes(database, REAL, path, title="Google Trends")
    assert volumes(database, REAL, path).provenance.synthetic is False
    [*_, latest] = ImportService(database).list_imports(REAL)
    assert latest.provenance is not None
