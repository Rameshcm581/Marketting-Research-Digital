"""Keyword research and the read side of keywords."""

import logging
import sqlite3
from collections.abc import Iterable
from dataclasses import dataclass

from publishing_research.agents.keywords.generator import (
    RULES_VERSION,
    plan_keywords,
    seed_keywords,
)
from publishing_research.db.database import Database
from publishing_research.db.repositories.keywords import KeywordRepository
from publishing_research.db.repositories.runs import RunRepository
from publishing_research.domain.enums import ProjectStatus, ResearchAgent
from publishing_research.domain.keyword import (
    KeywordCreate,
    KeywordIdea,
    KeywordMetric,
    KeywordRecord,
    keyword_key,
)
from publishing_research.domain.project import Project
from publishing_research.domain.run import ResearchRun
from publishing_research.errors import InputError, NotFoundError
from publishing_research.services.evidence import evidence_records_in, source_records_in
from publishing_research.services.projects import require_project

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class ResearchSummary:
    run_id: int
    rules_version: str
    keywords_added: tuple[KeywordCreate, ...]
    keywords_already_recorded: int
    ideas_added: int
    ideas_already_recorded: int
    notes: tuple[str, ...]


def add_missing_keywords(
    connection: sqlite3.Connection,
    project_id: int,
    run_id: int,
    candidates: Iterable[KeywordCreate],
    known: dict[str, int],
) -> list[KeywordCreate]:
    """Add the keywords not yet in the project. `known` maps key to ID and is updated.

    An existing keyword is never changed: its origin records how it first arrived.
    """
    repository = KeywordRepository(connection)
    added = []
    for candidate in candidates:
        key = keyword_key(candidate.text)
        if key not in known:
            known[key] = repository.add(project_id, run_id, candidate)
            added.append(candidate)
    return added


def ensure_seed_keywords(
    connection: sqlite3.Connection, project: Project, run_id: int, known: dict[str, int]
) -> int:
    """Record the user's keywords first, so they keep the origin user_entered."""
    return len(add_missing_keywords(connection, project.id, run_id, seed_keywords(project), known))


def _records_in(connection: sqlite3.Connection, project_id: int) -> list[KeywordRecord]:
    repository = KeywordRepository(connection)
    evidence = {r.evidence.id: r for r in evidence_records_in(connection, project_id)}
    sources = {r.source.id: r for r in source_records_in(connection, project_id)}
    metrics: dict[int, list[KeywordMetric]] = {}
    for link in repository.metric_links(project_id):
        record = evidence.get(link.evidence_id)
        # Evidence outside this project is not in the map and can never count.
        if record is not None:
            metrics.setdefault(link.keyword_id, []).append(
                KeywordMetric(
                    id=link.id,
                    keyword_id=link.keyword_id,
                    metric_kind=link.metric_kind,
                    evidence_record=record,
                    source_record=sources[record.evidence.source_id],
                )
            )
    return [
        KeywordRecord(keyword=keyword, metrics=tuple(metrics.get(keyword.id, ())))
        for keyword in repository.list_for_project(project_id)
    ]


class KeywordService:
    def __init__(self, database: Database) -> None:
        self._database = database

    def research(self, project_id: int) -> ResearchSummary:
        """Run the rules and save whatever is new. Repeating it adds no duplicates."""
        with self._database.transaction(write=True) as connection:
            project = require_project(connection, project_id)
            if project.status is ProjectStatus.ARCHIVED:
                raise InputError(f"Project {project_id} is archived; restore it first")
            plan = plan_keywords(project)
            runs = RunRepository(connection)
            run_id = runs.start(
                project_id,
                ResearchAgent.KEYWORD_RESEARCH,
                {
                    "rules_version": RULES_VERSION,
                    **project.model_dump(
                        mode="json",
                        include={
                            "category", "niche", "target_audience", "target_country",
                            "language", "product_format", "research_keywords",
                        },
                    ),
                },
            )  # fmt: skip
            repository = KeywordRepository(connection)
            added = add_missing_keywords(
                connection, project_id, run_id, plan.keywords, repository.ids_by_key(project_id)
            )
            known_ideas = repository.idea_keys(project_id)
            ideas_added = 0
            for idea in plan.ideas:
                identity = (idea.idea_type, keyword_key(idea.title))
                if identity not in known_ideas:
                    known_ideas.add(identity)
                    repository.add_idea(project_id, run_id, idea)
                    ideas_added += 1
            runs.complete(run_id)
        logger.info(
            "Keyword research run %d: %d keywords, %d ideas added", run_id, len(added), ideas_added
        )
        return ResearchSummary(
            run_id=run_id,
            rules_version=RULES_VERSION,
            keywords_added=tuple(added),
            keywords_already_recorded=len(plan.keywords) - len(added),
            ideas_added=ideas_added,
            ideas_already_recorded=len(plan.ideas) - ideas_added,
            notes=plan.notes,
        )

    def list_keywords(self, project_id: int) -> list[KeywordRecord]:
        with self._database.transaction() as connection:
            require_project(connection, project_id)
            return _records_in(connection, project_id)

    def get_keyword(self, keyword_id: int) -> KeywordRecord:
        with self._database.transaction() as connection:
            keyword = KeywordRepository(connection).get(keyword_id)
            if keyword is None:
                raise NotFoundError(f"Keyword {keyword_id} does not exist")
            records = _records_in(connection, keyword.project_id)
        return next(r for r in records if r.keyword.id == keyword_id)

    def list_ideas(self, project_id: int) -> list[KeywordIdea]:
        with self._database.transaction() as connection:
            require_project(connection, project_id)
            return KeywordRepository(connection).list_ideas(project_id)

    def list_runs(self, project_id: int) -> list[ResearchRun]:
        with self._database.transaction() as connection:
            require_project(connection, project_id)
            return RunRepository(connection).list_for_project(project_id)
