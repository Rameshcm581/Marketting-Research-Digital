import logging
import os
import socket
from pathlib import Path

import pytest

from publishing_research.db.database import Database
from publishing_research.domain.evidence import Source, SourceCreate
from publishing_research.domain.project import Project, ProjectCreate
from publishing_research.services.evidence import EvidenceService
from publishing_research.services.projects import ProjectService
from tests.factories import project_data, source_data

SAMPLE_FILE = Path(__file__).parent.parent / "data" / "samples" / "sample_projects.json"
# The application's own settings, and anything a model provider's library might read.
PRIVATE_PREFIXES = ("PR_", "ANTHROPIC_", "OPENAI_", "GEMINI_", "GOOGLE_")


@pytest.fixture(autouse=True)
def isolated_environment(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Keep the developer's .env, PR_* variables, API keys and log handlers out of tests."""
    for name in list(os.environ):
        if name.startswith(PRIVATE_PREFIXES) or name.endswith("_API_KEY"):
            monkeypatch.delenv(name)
    monkeypatch.chdir(tmp_path)
    yield
    logger = logging.getLogger("publishing_research")
    for handler in list(logger.handlers):
        logger.removeHandler(handler)
        handler.close()
    logger.setLevel(logging.NOTSET)


@pytest.fixture(autouse=True)
def no_network(monkeypatch: pytest.MonkeyPatch) -> None:
    """Every test must work offline."""

    def refuse(*_: object, **__: object) -> None:
        raise AssertionError("tests must not use the network")

    monkeypatch.setattr(socket.socket, "connect", refuse)
    monkeypatch.setattr(socket.socket, "connect_ex", refuse)
    monkeypatch.setattr(socket, "getaddrinfo", refuse)


@pytest.fixture
def database(tmp_path: Path) -> Database:
    db = Database(tmp_path / "test.db")
    db.migrate()
    return db


@pytest.fixture
def projects(database: Database) -> ProjectService:
    return ProjectService(database)


@pytest.fixture
def evidence(database: Database) -> EvidenceService:
    return EvidenceService(database)


@pytest.fixture
def project(projects: ProjectService) -> Project:
    return projects.create(ProjectCreate.model_validate(project_data()))


@pytest.fixture
def source(project: Project, evidence: EvidenceService) -> Source:
    return evidence.add_source(project.id, SourceCreate.model_validate(source_data()))
