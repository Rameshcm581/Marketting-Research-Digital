import logging
import sqlite3

from publishing_research.db.database import Database
from publishing_research.db.repositories.projects import ProjectRepository
from publishing_research.domain.enums import ProjectStatus
from publishing_research.domain.project import Project, ProjectCreate
from publishing_research.errors import NotFoundError

logger = logging.getLogger(__name__)


def require_project(connection: sqlite3.Connection, project_id: int) -> Project:
    project = ProjectRepository(connection).get(project_id)
    if project is None:
        raise NotFoundError(f"Project {project_id} does not exist")
    return project


class ProjectService:
    def __init__(self, database: Database) -> None:
        self._database = database

    def create(self, data: ProjectCreate) -> Project:
        with self._database.transaction(write=True) as connection:
            project = ProjectRepository(connection).add(data)
        logger.info("Created project %d", project.id)
        return project

    def get(self, project_id: int) -> Project:
        with self._database.transaction() as connection:
            return require_project(connection, project_id)

    def list_projects(self, *, include_archived: bool = False) -> list[Project]:
        with self._database.transaction() as connection:
            return ProjectRepository(connection).list_all(include_archived=include_archived)

    def archive(self, project_id: int) -> Project:
        return self._set_status(project_id, ProjectStatus.ARCHIVED)

    def restore(self, project_id: int) -> Project:
        return self._set_status(project_id, ProjectStatus.ACTIVE)

    def _set_status(self, project_id: int, status: ProjectStatus) -> Project:
        with self._database.transaction(write=True) as connection:
            if require_project(connection, project_id).status is not status:
                ProjectRepository(connection).set_status(project_id, status)
                logger.info("Project %d is now %s", project_id, status.value)
            return require_project(connection, project_id)
