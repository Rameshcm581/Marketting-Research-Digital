from pathlib import Path

import pytest
from pydantic import ValidationError

from publishing_research.db.database import Database
from publishing_research.domain.enums import SourceType
from publishing_research.domain.evidence import EvidenceCreate, Source, SourceCreate
from publishing_research.domain.keyword import SupportStatus
from publishing_research.domain.llm_policy import llm_block_reason
from publishing_research.domain.retraction import Retraction, RetractionCreate
from publishing_research.errors import DatabaseError, InputError, NotFoundError
from publishing_research.services.evidence import EvidenceService
from publishing_research.services.imports import ImportService
from publishing_research.services.keywords import KeywordService
from publishing_research.services.projects import ProjectService
from tests.factories import evidence_data, source_data
from tests.helpers import details, dump, make_project, metrics_csv, write_file

REASON = RetractionCreate(reason="Entered the wrong figures")
ALLOWED = {"llm_use_permission": "allowed", "llm_permission_basis": "my own survey"}


def add_evidence(service: EvidenceService, source_id: int) -> int:
    return service.add_evidence(EvidenceCreate.model_validate(evidence_data(source_id))).id


def test_retraction_keeps_history_unchanged(
    database: Database, evidence: EvidenceService, source: Source
) -> None:
    evidence_id = add_evidence(evidence, source.id)
    other_id = add_evidence(evidence, source.id)
    before = dump(database)
    retraction = evidence.retract_evidence(evidence_id, REASON)
    after = dump(database)

    assert retraction.evidence_id == evidence_id
    assert retraction.reason == "Entered the wrong figures"
    # Only the retractions table (and SQLite's own ID counter) may change.
    changed = {table for table in after if after[table] != before[table]}
    assert changed == {"retractions", "sqlite_sequence"}
    records = {r.evidence.id: r for r in evidence.list_evidence_records(1)}
    assert not records[evidence_id].is_active
    assert records[evidence_id].retraction == retraction
    assert records[other_id].is_active
    assert evidence.get_evidence(evidence_id) == records[evidence_id].evidence


def test_retracting_a_source_withdraws_all_its_evidence(
    database: Database, evidence: EvidenceService, source: Source
) -> None:
    ids = [add_evidence(evidence, source.id) for _ in range(2)]
    retraction = evidence.retract_source(source.id, REASON)
    [source_record] = evidence.list_source_records(1)
    assert not source_record.is_active
    assert source_record.retraction == retraction
    for record in evidence.list_evidence_records(1):
        assert not record.is_active
        assert record.source_retraction == retraction
        assert record.retraction is None  # derived, not copied onto each record
    assert [e.id for e in evidence.list_evidence(1)] == ids


def test_retraction_blocks_llm_use(evidence: EvidenceService, project: object) -> None:
    stored = evidence.add_source(1, SourceCreate.model_validate(source_data(**ALLOWED)))
    assert evidence.list_source_records(1)[0].llm_block_reason is None
    evidence.retract_source(stored.id, REASON)
    assert evidence.list_source_records(1)[0].llm_block_reason == "source is retracted"
    assert llm_block_reason(stored, retracted=True) == "source is retracted"


def test_double_and_redundant_retractions_are_refused(
    database: Database, evidence: EvidenceService, source: Source
) -> None:
    first, second = add_evidence(evidence, source.id), add_evidence(evidence, source.id)
    evidence.retract_evidence(first, REASON)
    with pytest.raises(InputError, match="already retracted"):
        evidence.retract_evidence(first, REASON)
    evidence.retract_source(source.id, REASON)
    before = dump(database)
    with pytest.raises(InputError, match="already retracted"):
        evidence.retract_source(source.id, REASON)
    with pytest.raises(InputError, match="already withdrawn"):
        evidence.retract_evidence(second, REASON)
    with pytest.raises(InputError, match="is retracted"):
        add_evidence(evidence, source.id)
    assert dump(database) == before


def test_database_refuses_evidence_on_a_retracted_source(
    database: Database, evidence: EvidenceService, source: Source
) -> None:
    evidence.retract_source(source.id, REASON)
    with (
        pytest.raises(DatabaseError, match="retracted source"),
        database.transaction(write=True) as connection,
    ):
        connection.execute(
            "INSERT INTO evidence (source_id, classification, excerpt, country, created_at)"
            " VALUES (?, 'observed', 'x', 'US', 'now')",
            (source.id,),
        )


@pytest.mark.parametrize("reason", ["", "  \n ", "x" * 1001, "bad\x00reason"])
def test_a_reason_is_required(reason: str) -> None:
    with pytest.raises(ValidationError):
        RetractionCreate(reason=reason)


@pytest.mark.parametrize("targets", [{}, {"source_id": 1, "evidence_id": 1}])
def test_a_retraction_has_exactly_one_target(targets: dict[str, int]) -> None:
    with pytest.raises(ValidationError, match="either"):
        Retraction(id=1, reason="r", retracted_at="2026-01-01T00:00:00Z", **targets)


def test_missing_and_archived_targets(
    database: Database, evidence: EvidenceService, source: Source
) -> None:
    evidence_id = add_evidence(evidence, source.id)
    with pytest.raises(NotFoundError):
        evidence.retract_source(99, REASON)
    with pytest.raises(NotFoundError):
        evidence.retract_evidence(99, REASON)
    ProjectService(database).archive(1)
    with pytest.raises(InputError, match="archived"):
        evidence.retract_source(source.id, REASON)
    with pytest.raises(InputError, match="archived"):
        evidence.retract_evidence(evidence_id, REASON)


# Cross-project isolation


@pytest.fixture
def two_projects(tmp_path: Path, database: Database) -> tuple[int, int]:
    """The same research and the same file in two projects."""
    path = write_file(tmp_path, metrics_csv("shared phrase,10,US,2025-01-01,2025-12-31"))
    ids = []
    for name in ("Alpha", "Beta"):
        project = make_project(database, name=name, niche="Ocean")
        KeywordService(database).research(project.id)
        ImportService(database).import_keyword_metrics(
            project.id, path, source_type=SourceType.DATA_PROVIDER, details=details(title=name)
        )
        ids.append(project.id)
    return ids[0], ids[1]


def test_every_listing_shows_only_its_own_project(
    database: Database, two_projects: tuple[int, int]
) -> None:
    evidence, keywords = EvidenceService(database), KeywordService(database)
    imports = ImportService(database)
    seen: dict[str, list[set[int]]] = {}
    for project_id in two_projects:
        listings = {
            "sources": {s.id for s in evidence.list_sources(project_id)},
            "source_records": {r.source.id for r in evidence.list_source_records(project_id)},
            "evidence": {e.id for e in evidence.list_evidence(project_id)},
            "keywords": {r.keyword.id for r in keywords.list_keywords(project_id)},
            "ideas": {i.id for i in keywords.list_ideas(project_id)},
            "runs": {r.id for r in keywords.list_runs(project_id)},
            "imports": {r.batch.id for r in imports.list_imports(project_id)},
            "metric_evidence": {
                m.evidence_record.evidence.id
                for r in keywords.list_keywords(project_id)
                for m in r.metrics
            },
        }
        for name, ids in listings.items():
            assert ids, name
            seen.setdefault(name, []).append(ids)
    for name, (first, second) in seen.items():
        assert first.isdisjoint(second), name


def test_retraction_in_one_project_does_not_touch_the_other(
    database: Database, two_projects: tuple[int, int]
) -> None:
    alpha, beta = two_projects

    def status(project_id: int) -> SupportStatus:
        records = KeywordService(database).list_keywords(project_id)
        return next(r for r in records if r.keyword.text == "shared phrase").status

    assert status(alpha) is status(beta) is SupportStatus.SUPPORTED
    [source] = EvidenceService(database).list_sources(alpha)
    EvidenceService(database).retract_source(source.id, REASON)
    assert status(alpha) is SupportStatus.UNVERIFIED
    assert status(beta) is SupportStatus.SUPPORTED
    assert all(r.is_active for r in EvidenceService(database).list_evidence_records(beta))
    assert all(r.is_active for r in EvidenceService(database).list_source_records(beta))
