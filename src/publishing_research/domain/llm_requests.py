"""An approved request after approval: its lifecycle, and how long its text is kept.

    previewed -> approved -> queued -> transmitting -> transmitted
                    |           |            \\------> failed
                    \\-----------\\--> cancelled

**Transmitting is the point of no return.** Cancelled means nothing was sent.
Failed does not: a failed request may have reached the provider.
"""

from datetime import datetime, timedelta
from enum import StrEnum
from typing import Annotated, Self

from pydantic import Field, model_validator

from publishing_research.domain.base import TEXT_BLOCK, DomainModel, length
from publishing_research.domain.llm import LlmTask, RecordId, RequestState

# The exact text of a request is kept this long. After that it may be deleted on
# command. Nothing is ever deleted automatically.
RETENTION_DAYS = 90
RETENTION_REASON = f"the retention period of {RETENTION_DAYS} days ended"
# Longer than any call may take (the longest timeout is 10 minutes). Only after this
# may a request left "transmitting" be recorded as ended.
STALE_AFTER = timedelta(hours=1)

CANCELLABLE_STATES = frozenset({RequestState.APPROVED, RequestState.QUEUED})
FINISHED_STATES = frozenset({RequestState.TRANSMITTED, RequestState.FAILED, RequestState.CANCELLED})


def expiry_for(created_at: datetime) -> datetime:
    return created_at + timedelta(days=RETENTION_DAYS)


class ReasonGiven(DomainModel):
    reason: Annotated[str, TEXT_BLOCK, length(1000)]


class DeletionCause(StrEnum):
    RETENTION = "retention"
    EXPLICIT = "explicit"


class DeletionSelection(DomainModel):
    """Which requests' text to delete. Exactly one way of choosing."""

    expired: bool = False
    request_ids: tuple[RecordId, ...] = ()
    project_id: RecordId | None = None
    source_id: RecordId | None = None

    @model_validator(mode="after")
    def _one_choice(self) -> Self:
        chosen = [
            self.expired,
            bool(self.request_ids),
            self.project_id is not None,
            self.source_id is not None,
        ]
        if sum(chosen) != 1:
            raise ValueError("choose expired requests, request IDs, a project or a source")
        return self

    @property
    def cause(self) -> DeletionCause:
        return DeletionCause.RETENTION if self.expired else DeletionCause.EXPLICIT


class RequestStatus(DomainModel):
    """Everything kept about a request apart from its text, which is not read here."""

    request_id: RecordId
    project_id: RecordId
    task: LlmTask
    provider: str
    model: str
    state: RequestState
    state_since: datetime
    created_at: datetime
    expires_at: datetime
    content_stored: bool
    content_deleted_at: datetime | None = None
    cleanup_pending: bool = False  # deleted from the tables, perhaps not yet from the files

    def is_expired(self, now: datetime) -> bool:
        return now >= self.expires_at


class DeletionPlan(DomainModel):
    selection: DeletionSelection
    eligible: tuple[RequestStatus, ...]
    # (request ID, why its text will not be deleted)
    skipped: tuple[tuple[int, str], ...] = ()


class DeletionResult(DomainModel):
    deleted: tuple[int, ...]
    skipped: tuple[tuple[int, str], ...] = ()
    batch_id: int | None = Field(default=None, gt=0)
    cleanup_complete: bool = True
