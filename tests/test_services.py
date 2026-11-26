import pytest

from publishing_research.db.database import Database
from publishing_research.domain.enums import ProjectStatus
from publishing_research.domain.evidence import EvidenceCreate, Source, SourceCreate
from publishing_research.domain.project import Project, ProjectCreate
from publishing_research.errors import DuplicateError, InputError, NotFoundError
from publishing_research.services.evidence import EvidenceService
from publishing_research.services.projects import ProjectService
from tests.factories import evidence_data, project_data, source_data


def test_project_round_trips_through_a_new_connection(
    database: Database, projects: ProjectService
) -> None:
    keywords = ["zebra", "apple", "mango"]
    created = projects.create(
        ProjectCreate.model_validate(project_data(research_keywords=keywords))
    )
    reloaded = ProjectService(Database(database.path)).get(created.id)
    assert reloaded == created
    assert reloaded.research_keywords == tuple(keywords)
    assert reloaded.status is ProjectStatus.ACTIVE
    assert not reloaded.is_sample


def test_duplicate_names_are_rejected_ignoring_case(
    projects: ProjectService, project: Project
) -> None:
    with pytest.raises(DuplicateError):
        projects.create(ProjectCreate.model_validate(project_data(name=project.name.upper())))
    assert len(projects.list_projects()) == 1


def test_archive_and_restore(projects: ProjectService, project: Project) -> None:
    archived = projects.archive(project.id)
    assert archived.status is ProjectStatus.ARCHIVED
    assert projects.archive(project.id) == archived  # repeating changes nothing
    assert projects.list_projects() == []
    assert projects.list_projects(include_archived=True) == [archived]
    assert projects.restore(project.id).status is ProjectStatus.ACTIVE


def test_missing_records_raise_not_found(
    projects: ProjectService, evidence: EvidenceService
) -> None:
    calls = [
        lambda: projects.get(99),
        lambda: projects.archive(99),
        lambda: evidence.get_source(99),
        lambda: evidence.get_evidence(99),
        lambda: evidence.list_sources(99),
        lambda: evidence.list_evidence(99),
        lambda: evidence.add_source(99, SourceCreate.model_validate(source_data())),
        lambda: evidence.add_evidence(EvidenceCreate.model_validate(evidence_data(99))),
    ]
    for call in calls:
        with pytest.raises(NotFoundError):
            call()


def test_source_and_evidence_round_trip(
    evidence: EvidenceService, project: Project, source: Source
) -> None:
    assert evidence.get_source(source.id) == source
    assert source.project_id == project.id
    record = evidence.add_evidence(
        EvidenceCreate.model_validate(
            evidence_data(
                source.id,
                classification="estimate",
                method_note="sum of inputs",
                metric_name="cost",
                metric_value=2.5,
                metric_unit="USD",
                period_start="2025-01-01",
                period_end="2025-01-01",
            )
        )
    )
    assert evidence.get_evidence(record.id) == record
    assert evidence.list_evidence(project.id) == [record]
    assert evidence.list_sources(project.id) == [source]


def test_evidence_country_defaults_to_the_source_and_can_differ(
    evidence: EvidenceService, source: Source
) -> None:
    default = evidence.add_evidence(EvidenceCreate.model_validate(evidence_data(source.id)))
    other = evidence.add_evidence(
        EvidenceCreate.model_validate(evidence_data(source.id, country="DE"))
    )
    assert (default.country, other.country) == ("US", "DE")


def test_evidence_is_listed_only_for_its_own_project(
    projects: ProjectService, evidence: EvidenceService, source: Source
) -> None:
    evidence.add_evidence(EvidenceCreate.model_validate(evidence_data(source.id)))
    other = projects.create(ProjectCreate.model_validate(project_data(name="Other")))
    assert evidence.list_evidence(other.id) == []
    assert evidence.list_sources(other.id) == []


def test_synthetic_sources_are_rejected_in_real_projects(
    evidence: EvidenceService, project: Project
) -> None:
    synthetic = SourceCreate.model_validate(
        source_data(is_synthetic=True, collection_method="sample_data")
    )
    with pytest.raises(InputError, match="Synthetic"):
        evidence.add_source(project.id, synthetic)
    assert evidence.list_sources(project.id) == []


def test_archived_projects_are_read_only(
    projects: ProjectService, evidence: EvidenceService, source: Source
) -> None:
    projects.archive(source.project_id)
    with pytest.raises(InputError, match="archived"):
        evidence.add_source(source.project_id, SourceCreate.model_validate(source_data()))
    with pytest.raises(InputError, match="archived"):
        evidence.add_evidence(EvidenceCreate.model_validate(evidence_data(source.id)))
    assert evidence.list_sources(source.project_id) == [source]
