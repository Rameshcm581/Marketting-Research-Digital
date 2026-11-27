"""The contract shared by every language-model provider.

A caller names records by ID. It cannot pass third-party text, and nothing here
has a setting that turns a check off.
"""

from datetime import datetime
from enum import StrEnum
from typing import Annotated, Self

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

from publishing_research.domain.base import BLANK_TO_NONE, TEXT_BLOCK, DomainModel, length
from publishing_research.domain.money import CostEstimate, PriceEntry

MAX_EVIDENCE_PER_REQUEST = 50
MAX_KEYWORDS_PER_REQUEST = 200
# Every measurement of every selected keyword is checked while the database is
# locked for writing. 200 keywords from one two-year Trends export need about 21,000.
MAX_KEYWORD_MEASUREMENTS_PER_REQUEST = 25_000
MAX_QUESTION_LENGTH = 500
MAX_RESPONSE_LENGTH = 200_000
_MAX_TOKENS = 10**9

Sha256 = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$")]
# Provider, model and request identifiers: short, and never free text.
Identifier = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9][A-Za-z0-9_.:/-]{0,119}$")]
RecordId = Annotated[int, Field(gt=0)]
TokenCount = Annotated[int, Field(ge=0, le=_MAX_TOKENS)]


class LlmTask(StrEnum):
    RESEARCH_SUMMARY = "research_summary"
    DEMAND_INTERPRETATION = "demand_interpretation"
    KEYWORD_EXPANSION = "keyword_expansion"


# These tasks interpret evidence, so without evidence no model is called.
TASKS_NEEDING_EVIDENCE = frozenset({LlmTask.RESEARCH_SUMMARY, LlmTask.DEMAND_INTERPRETATION})


class ProviderKind(StrEnum):
    OFFLINE = "offline"  # the built-in fake: nothing leaves the computer
    EXTERNAL = "external"  # content would be sent to another party


class StopReason(StrEnum):
    COMPLETED = "completed"
    REFUSED = "refused"
    TRUNCATED = "truncated"
    BLOCKED = "blocked"
    ERROR = "error"


class ErrorKind(StrEnum):
    AUTHENTICATION = "authentication"
    PERMISSION = "permission"
    INVALID_REQUEST = "invalid_request"
    RATE_LIMIT = "rate_limit"
    OVERLOADED = "overloaded"
    TIMEOUT = "timeout"
    CONNECTION = "connection"
    PROVIDER_ERROR = "provider_error"
    REFUSED = "refused"
    TRUNCATED = "truncated"
    BLOCKED = "blocked"
    INVALID_RESPONSE = "invalid_response"
    MODEL_MISMATCH = "model_mismatch"
    INTERRUPTED = "interrupted"


class RequestState(StrEnum):
    """Where a request is. See domain/llm_requests.py for the lifecycle."""

    PREVIEWED = "previewed"  # shown, not approved; nothing is stored
    APPROVED = "approved"
    QUEUED = "queued"  # budget set aside, waiting to be transmitted
    TRANSMITTING = "transmitting"  # can no longer be stopped or recalled
    TRANSMITTED = "transmitted"  # a usable answer came back
    FAILED = "failed"  # no usable answer; it may still have been sent
    CANCELLED = "cancelled"  # ended before transmission: nothing was sent


class _Exact(BaseModel):
    """Unlike DomainModel, this never strips or converts: what is shown is what is sent."""

    model_config = ConfigDict(frozen=True, extra="forbid", strict=True, hide_input_in_errors=True)


class RequestSpec(DomainModel):
    """What a caller may ask for."""

    project_id: RecordId
    task: LlmTask
    evidence_ids: tuple[RecordId, ...] = Field(default=(), max_length=MAX_EVIDENCE_PER_REQUEST)
    keyword_ids: tuple[RecordId, ...] = Field(default=(), max_length=MAX_KEYWORDS_PER_REQUEST)
    # The only free text. It is the user's own, link-checked and shown in the preview.
    question: Annotated[
        Annotated[str, TEXT_BLOCK, length(MAX_QUESTION_LENGTH)] | None, BLANK_TO_NONE
    ] = None
    provider: Identifier | None = None
    model: Identifier | None = None
    max_output_tokens: int | None = Field(default=None, gt=0)

    @model_validator(mode="after")
    def _check(self) -> Self:
        for name, ids in (("evidence_ids", self.evidence_ids), ("keyword_ids", self.keyword_ids)):
            if len(set(ids)) != len(ids):
                raise ValueError(f"{name} must not repeat an ID")
        if (self.provider is None) != (self.model is None):
            raise ValueError("give both a provider and a model, or neither")
        return self


class ProviderRequest(_Exact):
    """Everything an adapter is given. It is the whole of what may be transmitted."""

    model: Identifier
    system_instructions: str = Field(min_length=1)
    user_prompt: str = Field(min_length=1)
    max_output_tokens: int = Field(gt=0)


class Usage(_Exact):
    """Token counts as the provider reported them. None means not reported."""

    input_tokens: TokenCount | None = None
    output_tokens: TokenCount | None = None
    cached_input_tokens: TokenCount | None = None
    reasoning_tokens: TokenCount | None = None


class ProviderResult(_Exact):
    """What an adapter returns, before the gateway has checked it."""

    text: str = Field(max_length=MAX_RESPONSE_LENGTH)
    model: Identifier
    stop_reason: StopReason
    usage: Usage = Usage()
    request_id: Identifier | None = None


class EvidenceReference(_Exact):
    ref: str
    evidence_id: int
    source_id: int
    grant_id: int
    text_sha256: Sha256


class KeywordReference(_Exact):
    ref: str
    keyword_id: int
    source_ids: tuple[int, ...]


class RequestPreview(_Exact):
    """Exactly what would be sent, and the most it is expected to cost."""

    plan_id: Sha256
    project_id: int
    task: LlmTask
    provider: Identifier
    provider_kind: ProviderKind
    model: Identifier
    prompt_id: str
    prompt_version: int
    prompt_sha256: Sha256
    request: ProviderRequest
    exact_content: str  # the canonical form of `request`
    content_sha256: Sha256
    evidence: tuple[EvidenceReference, ...]
    keywords: tuple[KeywordReference, ...]
    price: PriceEntry
    estimate: CostEstimate
    timeout_seconds: int
    attempt: int  # 1 for the first time this content is sent
    budget_limit_micro_usd: int
    budget_remaining_micro_usd: int

    @property
    def state(self) -> RequestState:
        return RequestState.PREVIEWED

    @property
    def system_instructions(self) -> str:
        return self.request.system_instructions

    @property
    def user_prompt(self) -> str:
        return self.request.user_prompt


class Approval(_Exact):
    """A decision to send one previewed request once, at no more than its estimate."""

    plan_id: Sha256
    cost_micro_usd: int = Field(ge=0)


class LLMResponse(_Exact):
    """A checked, normalised answer. It is model output: never evidence, never a source."""

    request_id: int  # the execution log entry
    provider: Identifier
    provider_kind: ProviderKind  # offline means the fake: no model produced the text
    model: Identifier
    task: LlmTask
    text: str
    usage: Usage
    provider_request_id: Identifier | None
    estimated_micro_usd: int
    computed_micro_usd: int | None  # from reported usage; None if not fully reported
    latency_ms: int
    evidence_ids: tuple[int, ...]
    keyword_ids: tuple[int, ...]


class GrantCreate(DomainModel):
    """Permission to send one evidence record, given after reading its exact text."""

    basis: Annotated[str, TEXT_BLOCK, length(1000)]
    text_sha256: Sha256  # the fingerprint shown with the text


class RevocationCreate(DomainModel):
    reason: Annotated[str, TEXT_BLOCK, length(1000)]


class SourceRevocation(DomainModel):
    """Permission for LLM use taken away from a source, for good."""

    id: RecordId
    source_id: RecordId
    reason: str
    revoked_at: datetime


class EvidenceGrant(DomainModel):
    id: RecordId
    evidence_id: RecordId
    text_sha256: Sha256
    basis: str
    granted_at: datetime
    revoked_at: datetime | None = None

    @property
    def is_active(self) -> bool:
        return self.revoked_at is None
