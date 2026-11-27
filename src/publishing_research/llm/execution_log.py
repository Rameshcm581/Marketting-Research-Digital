"""The record of what was approved for sending, and of what happened."""

import sqlite3
from dataclasses import asdict, dataclass, field
from datetime import datetime
from typing import Protocol

from publishing_research.db.database import Database
from publishing_research.db.repositories.llm import LlmRepository
from publishing_research.db.repositories.llm_requests import LlmRequestRepository
from publishing_research.domain.llm import (
    ErrorKind,
    RequestPreview,
    RequestState,
    StopReason,
    Usage,
)
from publishing_research.domain.llm_payload import canonical_json
from publishing_research.domain.llm_requests import expiry_for


@dataclass(frozen=True)
class ExecutionOutcome:
    """Identifiers, counts and fingerprints only. The answer's text is not logged."""

    status: str  # succeeded, failed or interrupted
    may_have_been_processed: bool
    latency_ms: int
    error_kind: ErrorKind | None = None
    stop_reason: StopReason | None = None
    model_reported: str | None = None
    provider_request_id: str | None = None
    usage: Usage = field(default_factory=Usage)
    computed_micro_usd: int | None = None
    response_sha256: str | None = None


class ExecutionLog(Protocol):
    def start(self, connection: sqlite3.Connection, preview: RequestPreview) -> int:
        """Record an approved request, in the same transaction as the permission check.
        The gateway goes no further unless the database then holds the record."""

    def finish(self, request_id: int, outcome: ExecutionOutcome) -> None:
        """Record what happened, once, and the state the request ends in."""


class DatabaseExecutionLog:
    """Kept in the research database beside the records that were sent."""

    def __init__(self, database: Database) -> None:
        self._database = database

    def start(self, connection: sqlite3.Connection, preview: RequestPreview) -> int:
        repository = LlmRepository(connection)
        request_id = repository.add_request(
            {
                "project_id": preview.project_id,
                "plan_id": preview.plan_id,
                "task": preview.task.value,
                "provider": preview.provider,
                "provider_kind": preview.provider_kind.value,
                "model": preview.model,
                "prompt_id": preview.prompt_id,
                "prompt_version": preview.prompt_version,
                "prompt_sha256": preview.prompt_sha256,
                "content_sha256": preview.content_sha256,
                "price_entry": canonical_json(preview.price.model_dump(mode="json")),
                "estimated_input_tokens": preview.estimate.input_tokens,
                "max_output_tokens": preview.estimate.output_tokens,
                "estimated_micro_usd": preview.estimate.cost_micro_usd,
            }
        )
        for item in preview.evidence:
            repository.add_request_evidence(
                request_id, item.evidence_id, item.grant_id, item.text_sha256
            )
        for keyword in preview.keywords:
            repository.add_request_keyword(request_id, keyword.keyword_id)
        requests = LlmRequestRepository(connection)
        requests.add_content(request_id, preview.exact_content)
        created = requests.requested_at(request_id)
        expires = expiry_for(datetime.fromisoformat(created)).isoformat()
        requests.add_retention(request_id, created, expires)
        return request_id

    def finish(self, request_id: int, outcome: ExecutionOutcome) -> None:
        values = asdict(outcome)
        del values["usage"]
        values |= outcome.usage.model_dump()
        values["may_have_been_processed"] = int(outcome.may_have_been_processed)
        values["error_kind"] = outcome.error_kind and outcome.error_kind.value
        values["stop_reason"] = outcome.stop_reason and outcome.stop_reason.value
        ended = RequestState.TRANSMITTED if outcome.status == "succeeded" else RequestState.FAILED
        with self._database.transaction(write=True) as connection:
            LlmRepository(connection).add_outcome({**values, "request_id": request_id})
            LlmRequestRepository(connection).add_event(request_id, ended, values["error_kind"])
