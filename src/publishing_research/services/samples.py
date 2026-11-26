"""Load the synthetic sample dataset. Everything it creates is flagged as synthetic."""

import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from pydantic import ValidationError, field_validator

from publishing_research.db.database import Database
from publishing_research.db.repositories.projects import ProjectRepository
from publishing_research.domain.base import DomainModel
from publishing_research.domain.evidence import EvidenceCreate, SourceCreate
from publishing_research.domain.project import ProjectCreate
from publishing_research.errors import DuplicateError, InputError
from publishing_research.services.evidence import add_evidence_in, add_source_in

logger = logging.getLogger(__name__)


class SampleSource(DomainModel):
    source: SourceCreate
    # Validated as EvidenceCreate once the source has an ID.
    evidence: tuple[dict[str, Any], ...] = ()

    @field_validator("source")
    @classmethod
    def _must_be_synthetic(cls, source: SourceCreate) -> SourceCreate:
        if not source.is_synthetic:
            raise ValueError("every sample source must set is_synthetic to true")
        return source


class SampleProject(DomainModel):
    project: ProjectCreate
    sources: tuple[SampleSource, ...] = ()


class SampleFile(DomainModel):
    notice: str
    projects: tuple[SampleProject, ...]


@dataclass(frozen=True)
class SampleLoadResult:
    created: tuple[str, ...]
    skipped: tuple[str, ...]


def read_sample_file(path: Path) -> SampleFile:
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise InputError(f"Cannot read sample file {path}: {exc}") from exc
    try:
        return SampleFile.model_validate_json(text)
    except ValidationError as exc:
        raise InputError(f"Invalid sample file {path}: {exc}") from exc


def load_samples(database: Database, path: Path) -> SampleLoadResult:
    """Load everything or nothing. Sample projects that already exist are skipped."""
    sample_file = read_sample_file(path)
    created: list[str] = []
    skipped: list[str] = []
    with database.transaction(write=True) as connection:
        projects = ProjectRepository(connection)
        for sample in sample_file.projects:
            name = sample.project.name
            existing = projects.find_by_name(name)
            if existing is not None:
                if not existing.is_sample:
                    raise DuplicateError(f"A real project is already named '{name}'")
                skipped.append(name)
                continue
            project = projects.add(sample.project, is_sample=True)
            for entry in sample.sources:
                source = add_source_in(connection, project.id, entry.source)
                for record in entry.evidence:
                    if "source_id" in record:
                        raise InputError("Sample evidence must not set source_id")
                    try:
                        data = EvidenceCreate.model_validate({**record, "source_id": source.id})
                    except ValidationError as exc:
                        raise InputError(f"Invalid sample evidence in '{name}': {exc}") from exc
                    add_evidence_in(connection, data)
            created.append(name)
    logger.info("Sample load: %d created, %d skipped", len(created), len(skipped))
    return SampleLoadResult(tuple(created), tuple(skipped))
