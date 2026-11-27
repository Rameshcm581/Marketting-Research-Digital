"""Look after approved requests: list, cancel, end abandoned ones, delete their text.

Only the stored text of a request is ever deleted. Sources, evidence, keywords and
projects are never touched, and everything else about a request is kept.
"""

import json
import logging
import sqlite3
from collections.abc import Callable
from datetime import UTC, datetime

from publishing_research.db.database import Database
from publishing_research.db.repositories.evidence import EvidenceRepository
from publishing_research.db.repositories.llm import LlmRepository
from publishing_research.db.repositories.llm_requests import LlmRequestRepository
from publishing_research.domain.llm import RequestState
from publishing_research.domain.llm_requests import (
    CANCELLABLE_STATES,
    FINISHED_STATES,
    RETENTION_REASON,
    STALE_AFTER,
    DeletionPlan,
    DeletionResult,
    DeletionSelection,
    ReasonGiven,
    RequestStatus,
)
from publishing_research.errors import InputError, NotFoundError
from publishing_research.services.projects import require_project

logger = logging.getLogger(__name__)


def _utc_now() -> datetime:
    return datetime.now(UTC)


def _require_status(repository: LlmRequestRepository, request_id: int) -> RequestStatus:
    status = repository.status(request_id)
    if status is None:
        raise NotFoundError(f"Request {request_id} does not exist")
    return status


def cancel_in(connection: sqlite3.Connection, request_id: int, reason: str) -> None:
    """Cancel a request that has not started transmitting. Nothing of it was sent."""
    repository = LlmRequestRepository(connection)
    status = _require_status(repository, request_id)
    if status.state not in CANCELLABLE_STATES:
        raise InputError(
            f"Request {request_id} is {status.state.value} and cannot be cancelled. "
            "Once transmission has started it cannot be recalled."
        )
    repository.add_event(request_id, RequestState.CANCELLED, reason)


class RequestService:
    def __init__(self, database: Database, *, now: Callable[[], datetime] = _utc_now) -> None:
        self._database = database
        self._now = now

    def list_requests(self, project_id: int | None = None) -> list[RequestStatus]:
        with self._database.transaction() as connection:
            if project_id is not None:
                require_project(connection, project_id)
            return LlmRequestRepository(connection).statuses(project_id)

    def get(self, request_id: int) -> RequestStatus:
        with self._database.transaction() as connection:
            return _require_status(LlmRequestRepository(connection), request_id)

    # ---- lifecycle

    def cancel(self, request_id: int, data: ReasonGiven) -> RequestStatus:
        with self._database.transaction(write=True) as connection:
            cancel_in(connection, request_id, data.reason)
        logger.info("Cancelled LLM request %d", request_id)
        return self.get(request_id)

    def close_abandoned(self, request_id: int, data: ReasonGiven) -> RequestStatus:
        """Record that a request left "transmitting", by a crash for example, has ended.

        It is recorded as failed and **possibly sent**, never as unsent.
        """
        with self._database.transaction(write=True) as connection:
            repository = LlmRequestRepository(connection)
            status = _require_status(repository, request_id)
            if status.state is not RequestState.TRANSMITTING:
                raise InputError(
                    f"Request {request_id} is {status.state.value}; only a request left "
                    "transmitting can be closed"
                )
            if self._now() - status.state_since < STALE_AFTER:
                raise InputError(
                    f"Request {request_id} may still be in progress. It can be closed one "
                    "hour after transmission started."
                )
            LlmRepository(connection).add_outcome(
                {
                    "request_id": request_id,
                    "status": "interrupted",
                    "error_kind": "interrupted",
                    "may_have_been_processed": 1,
                    "latency_ms": 0,
                }
            )
            repository.add_event(request_id, RequestState.FAILED, data.reason)
        logger.info("Closed abandoned LLM request %d", request_id)
        return self.get(request_id)

    # ---- deleting stored text

    def _plan_in(
        self, connection: sqlite3.Connection, selection: DeletionSelection
    ) -> DeletionPlan:
        repository = LlmRequestRepository(connection)
        now = self._now()
        if selection.expired:
            chosen = [s for s in repository.statuses() if s.content_stored and s.is_expired(now)]
        elif selection.request_ids:
            chosen = [_require_status(repository, i) for i in sorted(set(selection.request_ids))]
        elif selection.project_id is not None:
            require_project(connection, selection.project_id)
            chosen = repository.statuses(selection.project_id)
        else:
            assert selection.source_id is not None  # noqa: S101 - one choice is required
            if EvidenceRepository(connection).get_source(selection.source_id) is None:
                raise NotFoundError(f"Source {selection.source_id} does not exist")
            using = repository.ids_using_source(selection.source_id)
            chosen = [s for s in repository.statuses() if s.request_id in using]
        eligible, skipped = [], []
        for status in chosen:
            if not status.content_stored:
                skipped.append((status.request_id, "its text has already been deleted"))
            elif status.state not in FINISHED_STATES:
                skipped.append(
                    (
                        status.request_id,
                        f"it is {status.state.value}, not finished: cancel or close it first",
                    )
                )
            else:
                eligible.append(status)
        return DeletionPlan(selection=selection, eligible=tuple(eligible), skipped=tuple(skipped))

    def plan_deletion(self, selection: DeletionSelection) -> DeletionPlan:
        """The dry run: what would be deleted. It changes nothing."""
        with self._database.transaction() as connection:
            return self._plan_in(connection, selection)

    def delete_content(
        self, selection: DeletionSelection, reason: ReasonGiven | None = None
    ) -> DeletionResult:
        """Delete the stored text of finished requests, then clean the database files.

        The records and the deletion are one transaction: after an interruption
        either all of it happened or none of it. Cleaning the files is a second step
        that is recorded when done, and can be completed later.
        """
        if selection.expired:
            why = RETENTION_REASON
        elif reason is None:
            raise InputError("Deleting before the retention period ends needs a reason")
        else:
            why = reason.reason
        batch_id = None
        with self._database.transaction(write=True) as connection:
            plan = self._plan_in(connection, selection)  # decided under the write lock
            if plan.eligible:
                repository = LlmRequestRepository(connection)
                at = self._now().isoformat()
                batch_id = repository.add_batch(
                    selection.cause.value,
                    why,
                    json.dumps(selection.model_dump(mode="json"), sort_keys=True),
                    at,
                )
                for status in plan.eligible:
                    repository.delete_content(status.request_id, batch_id, at)
        deleted = tuple(status.request_id for status in plan.eligible)
        if batch_id is not None:
            logger.info("Deletion batch %d: text of %d LLM request(s)", batch_id, len(deleted))
        return DeletionResult(
            deleted=deleted,
            skipped=plan.skipped,
            batch_id=batch_id,
            cleanup_complete=self.complete_cleanups(),
        )

    def complete_cleanups(self) -> bool:
        """Clean the files after any deletion not yet recorded as cleaned.

        False if it could not be done now, for example because the database is open
        elsewhere. It is safe to run again.
        """
        with self._database.transaction() as connection:
            waiting = LlmRequestRepository(connection).batches_awaiting_cleanup()
        if not waiting:
            return True
        if not self._database.compact():
            logger.warning("File cleanup after deletion is still pending")
            return False
        with self._database.transaction(write=True) as connection:
            repository = LlmRequestRepository(connection)
            for batch_id in waiting:  # only those deleted before the cleaning started
                repository.add_cleanup(batch_id, self._now().isoformat())
        return True
