import logging
import sqlite3

from publishing_research.db.database import Database
from publishing_research.db.repositories.evidence import EvidenceRepository
from publishing_research.db.repositories.llm import LlmRepository
from publishing_research.db.repositories.retractions import RetractionRepository
from publishing_research.domain.enums import ProjectStatus
from publishing_research.domain.evidence import Evidence, EvidenceCreate, Source, SourceCreate
from publishing_research.domain.metrics import trends_evidence_problem
from publishing_research.domain.provenance import (
    conflict_message,
    google_trends_conflict,
    is_search_volume_claim,
)
from publishing_research.domain.retraction import (
    EvidenceRecord,
    Retraction,
    RetractionCreate,
    SourceRecord,
)
from publishing_research.errors import InputError, NotFoundError
from publishing_research.services.projects import require_project

logger = logging.getLogger(__name__)


def _require_active_project(connection: sqlite3.Connection, project_id: int, action: str) -> None:
    if require_project(connection, project_id).status is ProjectStatus.ARCHIVED:
        raise InputError(f"Project {project_id} is archived; restore it before {action}")


def _require_source(connection: sqlite3.Connection, source_id: int) -> Source:
    source = EvidenceRepository(connection).get_source(source_id)
    if source is None:
        raise NotFoundError(f"Source {source_id} does not exist")
    return source


def source_records_in(connection: sqlite3.Connection, project_id: int) -> list[SourceRecord]:
    """Every source of a project, retracted ones included, with its standing."""
    retracted = {
        r.source_id: r for r in RetractionRepository(connection).list_for_project(project_id)
    }
    permissions = LlmRepository(connection)
    revoked = (
        permissions.revoked_sources(project_id) if permissions.can_hold_revocations() else set()
    )
    return [
        SourceRecord(
            source=source,
            retraction=retracted.get(source.id),
            llm_revoked=source.id in revoked,
        )
        for source in EvidenceRepository(connection).list_sources(project_id)
    ]


def evidence_records_in(connection: sqlite3.Connection, project_id: int) -> list[EvidenceRecord]:
    retractions = RetractionRepository(connection).list_for_project(project_id)
    by_source = {r.source_id: r for r in retractions if r.source_id is not None}
    by_evidence = {r.evidence_id: r for r in retractions if r.evidence_id is not None}
    return [
        EvidenceRecord(
            evidence=item,
            retraction=by_evidence.get(item.id),
            source_retraction=by_source.get(item.source_id),
        )
        for item in EvidenceRepository(connection).list_evidence(project_id)
    ]


def add_source_in(connection: sqlite3.Connection, project_id: int, data: SourceCreate) -> Source:
    project = require_project(connection, project_id)
    if project.status is ProjectStatus.ARCHIVED:
        raise InputError(f"Project {project_id} is archived; restore it before adding sources")
    if data.is_synthetic and not project.is_sample:
        raise InputError("Synthetic sample sources cannot be added to a real project")
    return EvidenceRepository(connection).add_source(project_id, data)


def add_evidence_in(connection: sqlite3.Connection, data: EvidenceCreate) -> Evidence:
    source = _require_source(connection, data.source_id)
    _require_active_project(connection, source.project_id, "adding evidence")
    if RetractionRepository(connection).for_source(source.id) is not None:
        raise InputError(f"Source {source.id} is retracted; evidence cannot be added to it")
    problem = trends_evidence_problem(source, data)
    if problem is not None:
        raise InputError(problem)
    if is_search_volume_claim(data.metric_name, data.metric_unit):
        field = google_trends_conflict(
            {
                "The source title": source.title,
                "The source publisher": source.publisher,
                "The source URL": source.url,
                "The source reference": source.reference,
                "The method note": data.method_note,
            }
        )
        if field is not None:
            raise InputError(conflict_message(field))
    resolved = data.model_copy(update={"country": data.country or source.country})
    return EvidenceRepository(connection).add_evidence(resolved)


class EvidenceService:
    def __init__(self, database: Database) -> None:
        self._database = database

    def add_source(self, project_id: int, data: SourceCreate) -> Source:
        with self._database.transaction(write=True) as connection:
            source = add_source_in(connection, project_id, data)
        logger.info("Added source %d to project %d", source.id, project_id)
        return source

    def add_evidence(self, data: EvidenceCreate) -> Evidence:
        with self._database.transaction(write=True) as connection:
            evidence = add_evidence_in(connection, data)
        logger.info("Added evidence %d to source %d", evidence.id, evidence.source_id)
        return evidence

    def get_source(self, source_id: int) -> Source:
        with self._database.transaction() as connection:
            source = EvidenceRepository(connection).get_source(source_id)
        if source is None:
            raise NotFoundError(f"Source {source_id} does not exist")
        return source

    def get_evidence(self, evidence_id: int) -> Evidence:
        with self._database.transaction() as connection:
            evidence = EvidenceRepository(connection).get_evidence(evidence_id)
        if evidence is None:
            raise NotFoundError(f"Evidence {evidence_id} does not exist")
        return evidence

    def list_sources(self, project_id: int) -> list[Source]:
        with self._database.transaction() as connection:
            require_project(connection, project_id)
            return EvidenceRepository(connection).list_sources(project_id)

    def list_evidence(self, project_id: int) -> list[Evidence]:
        with self._database.transaction() as connection:
            require_project(connection, project_id)
            return EvidenceRepository(connection).list_evidence(project_id)

    def list_source_records(self, project_id: int) -> list[SourceRecord]:
        """Sources with retraction status. Use this wherever standing matters."""
        with self._database.transaction() as connection:
            require_project(connection, project_id)
            return source_records_in(connection, project_id)

    def list_evidence_records(self, project_id: int) -> list[EvidenceRecord]:
        with self._database.transaction() as connection:
            require_project(connection, project_id)
            return evidence_records_in(connection, project_id)

    def retract_source(self, source_id: int, data: RetractionCreate) -> Retraction:
        """Withdraw a source and, with it, all of its evidence. Nothing is deleted."""
        with self._database.transaction(write=True) as connection:
            source = _require_source(connection, source_id)
            _require_active_project(connection, source.project_id, "retracting records")
            repository = RetractionRepository(connection)
            if repository.for_source(source_id) is not None:
                raise InputError(f"Source {source_id} is already retracted")
            retraction = repository.retract_source(source_id, data)
        logger.info("Retracted source %d", source_id)
        return retraction

    def retract_evidence(self, evidence_id: int, data: RetractionCreate) -> Retraction:
        with self._database.transaction(write=True) as connection:
            evidence = EvidenceRepository(connection).get_evidence(evidence_id)
            if evidence is None:
                raise NotFoundError(f"Evidence {evidence_id} does not exist")
            source = _require_source(connection, evidence.source_id)
            _require_active_project(connection, source.project_id, "retracting records")
            repository = RetractionRepository(connection)
            if repository.for_evidence(evidence_id) is not None:
                raise InputError(f"Evidence {evidence_id} is already retracted")
            if repository.for_source(source.id) is not None:
                raise InputError(
                    f"Evidence {evidence_id} is already withdrawn because source "
                    f"{source.id} is retracted"
                )
            retraction = repository.retract_evidence(evidence_id, data)
        logger.info("Retracted evidence %d", evidence_id)
        return retraction
