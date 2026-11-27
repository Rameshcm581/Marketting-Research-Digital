"""The only way from this application to a model provider.

    preview(spec)             route, check every rule, build the exact request, price it
    execute(spec, approval)   do all of that again, require the approval to match,
                              reserve budget, record, call once, check, settle
    approve, queue, transmit  the same in stages; every rule is checked again in
                              transmit, immediately before sending

In this version only the offline fake can be executed. It is off until the settings
enable it, is meant for tests, development and sample projects, and its answers say
nothing about any market. A real provider can be previewed but never called.

A denied request never reaches a provider. Nothing is retried and no other
provider or model is ever substituted.

Python cannot make a bypass impossible. Tests require that only this module uses
the registry and calls an adapter, so a bypass has to be a visible code change.
"""

import logging
import os
import sqlite3
import time
import uuid
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, date, datetime

from pydantic import SecretStr

from publishing_research.db.database import Database
from publishing_research.db.repositories.llm import LlmRepository
from publishing_research.db.repositories.llm_requests import LlmRequestRepository
from publishing_research.domain.llm import (
    Approval,
    ErrorKind,
    LLMResponse,
    ProviderKind,
    ProviderRequest,
    ProviderResult,
    RequestPreview,
    RequestSpec,
    RequestState,
    StopReason,
    Usage,
)
from publishing_research.domain.llm_payload import canonical_json, sha256_text, strings_in
from publishing_research.domain.llm_requests import ReasonGiven
from publishing_research.domain.money import (
    input_token_bound,
    select_price,
    token_cost,
    worst_case,
)
from publishing_research.errors import (
    ApprovalError,
    BudgetExceededError,
    Denial,
    LlmConfigurationError,
    LlmError,
    PolicyDeniedError,
    ProviderCallError,
)
from publishing_research.llm.budget import BudgetGate
from publishing_research.llm.config import LlmConfig
from publishing_research.llm.execution_log import (
    DatabaseExecutionLog,
    ExecutionLog,
    ExecutionOutcome,
)
from publishing_research.llm.policy import permitted_content
from publishing_research.llm.prompts import prompt_for, render_user_prompt
from publishing_research.llm.providers.base import ProviderAdapter, ProviderFailure
from publishing_research.llm.registry import (
    REAL_PROVIDERS_UNAVAILABLE,
    ModelSpec,
    ProviderRegistry,
    ProviderSpec,
)
from publishing_research.llm.secrets import contains_key, known_keys, redact
from publishing_research.services.llm_requests import cancel_in

logger = logging.getLogger(__name__)

_STOP_ERRORS = {
    StopReason.REFUSED: ErrorKind.REFUSED,
    StopReason.TRUNCATED: ErrorKind.TRUNCATED,
    StopReason.BLOCKED: ErrorKind.BLOCKED,
    StopReason.ERROR: ErrorKind.PROVIDER_ERROR,
}


def _utc_today() -> date:
    return datetime.now(UTC).date()


@dataclass(frozen=True)
class ApprovedRequest:
    """What `approve` hands back for `queue` and `transmit`.

    It lasts only as long as this program: the request's description is not stored,
    so after a restart an unsent request can only be cancelled. Altering it gains
    nothing, because what it describes must still match the stored approval.
    """

    request_id: int
    spec: RequestSpec
    plan_id: str
    attempt: int


@dataclass(frozen=True)
class _Route:
    provider: ProviderSpec
    model: ModelSpec


class LLMGateway:
    def __init__(
        self,
        database: Database,
        *,
        config: LlmConfig,
        registry: ProviderRegistry,
        budget: BudgetGate,
        execution_log: ExecutionLog | None = None,
        today: Callable[[], date] = _utc_today,
        environment: Mapping[str, str] | None = None,
    ) -> None:
        self._database = database
        self._config = config
        self._registry = registry
        self._budget = budget
        self._log = execution_log or DatabaseExecutionLog(database)
        self._today = today
        self._environment = os.environ if environment is None else environment
        self._reservations: dict[int, str] = {}  # request ID to budget call ID
        self._validate_configuration()

    def _validate_configuration(self) -> None:
        """Refuse a configuration that names anything unregistered or incapable."""
        if set(self._config.providers) - set(self._registry.provider_ids):
            raise LlmConfigurationError(
                "Invalid LLM configuration: llm.providers names an unregistered provider"
            )
        for task, route in self._config.tasks.items():
            self._capable(route.provider, route.model, task.value)
        if self._budget.limit_micro_usd > self._config.budget.monthly_micro_usd:
            raise LlmConfigurationError(
                "The budget in use is larger than llm.budget.monthly_usd allows"
            )

    def _capable(self, provider_id: str, model_id: str, task: str) -> _Route:
        provider = self._registry.provider(provider_id)
        model = self._registry.model(provider_id, model_id)
        if task not in model.tasks:
            raise LlmConfigurationError(f"{model_id} is not registered for the task {task}")
        return _Route(provider, model)

    def _route(self, spec: RequestSpec) -> _Route:
        """The caller's choice, else the configured one. Never a substitute."""
        if not self._config.enabled:
            raise LlmConfigurationError("Language-model use is switched off (llm.enabled)")
        provider_id, model_id = spec.provider, spec.model
        if provider_id is None or model_id is None:
            configured = self._config.tasks.get(spec.task)
            if configured is None:
                raise LlmConfigurationError(
                    f"No provider and model are configured for the task {spec.task.value}"
                )
            provider_id, model_id = configured.provider, configured.model
        route = self._capable(provider_id, model_id, spec.task.value)
        settings = self._config.providers.get(provider_id)
        if settings is None or not settings.enabled:
            raise LlmConfigurationError(f"The provider {provider_id} is not enabled")
        return route

    def _known_keys(self) -> tuple[SecretStr, ...]:
        """Every API key that can be seen, so that none is sent, logged or returned."""
        others = (name for name in self._environment if name.endswith("_API_KEY"))
        return known_keys({*self._registry.key_variables, *others}, self._environment)

    def _build(
        self,
        connection: sqlite3.Connection,
        spec: RequestSpec,
        route: _Route,
        attempt: int | None = None,
    ) -> RequestPreview:
        """`attempt` is given only when rebuilding a request that is already recorded,
        so that its own record does not count against it."""
        content = permitted_content(connection, spec, route.provider.kind)
        prompt = prompt_for(spec.task)
        user_prompt = render_user_prompt(content.data)
        keys = self._known_keys()
        if any(contains_key(t, keys) for t in (*strings_in(content.data), prompt.system)):
            raise PolicyDeniedError([Denial("request", "the content to be sent has an API key")])

        limit = self._config.limits.max_output_tokens
        output_tokens = spec.max_output_tokens or min(limit, route.model.max_output_tokens)
        if output_tokens > min(limit, route.model.max_output_tokens):
            raise LlmError("The requested output limit is larger than is allowed")
        input_tokens = input_token_bound(prompt.system, user_prompt)
        if input_tokens > route.model.max_input_tokens:
            raise LlmError("The request is too large for this model; send fewer records")
        price = select_price(route.model.prices, self._today())
        estimate = worst_case(input_tokens, output_tokens, price)

        request = ProviderRequest(
            model=route.model.model_id,
            system_instructions=prompt.system,
            user_prompt=user_prompt,
            max_output_tokens=output_tokens,
        )
        exact = canonical_json(request.model_dump(mode="json"))
        content_sha256 = sha256_text(exact)
        if attempt is None:  # counted from the database: a replaced log cannot reset it
            earlier = LlmRepository(connection).count_requests(spec.project_id, content_sha256)
            attempt = 1 + earlier
        timeout = self._config.limits.timeout_seconds
        # Anything the user is shown that matters is part of the identity of the plan.
        plan_id = sha256_text(
            canonical_json(
                {
                    "project_id": spec.project_id,
                    "task": spec.task.value,
                    "provider": route.provider.provider_id,
                    "provider_kind": route.provider.kind.value,
                    "content_sha256": content_sha256,
                    "prompt": [prompt.prompt_id, prompt.version, prompt.sha256],
                    "evidence": [e.model_dump(mode="json") for e in content.evidence],
                    "keywords": [k.model_dump(mode="json") for k in content.keywords],
                    "price": price.model_dump(mode="json"),
                    "estimate": estimate.model_dump(mode="json"),
                    "timeout_seconds": timeout,
                    "budget_limit_micro_usd": self._budget.limit_micro_usd,
                    "attempt": attempt,
                }
            )
        )
        return RequestPreview(
            plan_id=plan_id,
            project_id=spec.project_id,
            task=spec.task,
            provider=route.provider.provider_id,
            provider_kind=route.provider.kind,
            model=route.model.model_id,
            prompt_id=prompt.prompt_id,
            prompt_version=prompt.version,
            prompt_sha256=prompt.sha256,
            request=request,
            exact_content=exact,
            content_sha256=content_sha256,
            evidence=content.evidence,
            keywords=content.keywords,
            price=price,
            estimate=estimate,
            timeout_seconds=timeout,
            attempt=attempt,
            budget_limit_micro_usd=self._budget.limit_micro_usd,
            budget_remaining_micro_usd=self._budget.remaining_micro_usd(),
        )

    def preview(self, spec: RequestSpec) -> RequestPreview:
        """What would be sent. No adapter is created and nothing is sent or recorded."""
        route = self._route(spec)
        try:
            with self._database.transaction() as connection:
                return self._build(connection, spec, route)
        except PolicyDeniedError as exc:
            self._log_denial(spec, exc)
            raise

    @staticmethod
    def _log_denial(spec: RequestSpec, error: PolicyDeniedError) -> None:
        # Record IDs and fixed reasons only. Denied content is never written anywhere.
        logger.warning(
            "Denied an LLM request for project %d: %s",
            spec.project_id,
            "; ".join(str(denial) for denial in error.denials),
        )

    # ---- sending

    def _sendable_route(self, spec: RequestSpec) -> _Route:
        route = self._route(spec)
        # Unconditional in this version. No setting, budget object or log unlocks it.
        if route.provider.kind is not ProviderKind.OFFLINE:
            raise LlmConfigurationError(REAL_PROVIDERS_UNAVAILABLE)
        return route

    def _record_approval(
        self,
        connection: sqlite3.Connection,
        spec: RequestSpec,
        route: _Route,
        approval: Approval,
    ) -> tuple[RequestPreview, int]:
        preview = self._build(connection, spec, route)
        self._require_match(preview, approval)
        request_id = self._log.start(connection, preview)
        requests = LlmRequestRepository(connection)
        # Single use rests on this record, whatever log was supplied.
        if not requests.is_recorded(request_id, preview.plan_id):
            raise LlmError("The request was not recorded in the database, so nothing was sent")
        requests.add_event(request_id, RequestState.APPROVED)
        return preview, request_id

    @staticmethod
    def _require_approval_object(approval: Approval) -> None:
        if not isinstance(approval, Approval):
            raise ApprovalError("An approval of the previewed request is required")

    def execute(self, spec: RequestSpec, approval: Approval) -> LLMResponse:
        """Approve, queue and transmit one request, once.

        It all happens in **one write transaction**: the permission check is made in
        the same transaction that marks the request as transmitting, immediately
        before it is sent, and no revocation can come between them.
        """
        self._require_approval_object(approval)
        route = self._sendable_route(spec)
        call_id = uuid.uuid4().hex  # unique even across research databases
        reserved = False
        try:
            with self._database.transaction(write=True) as connection:
                preview, request_id = self._record_approval(connection, spec, route, approval)
                adapter = self._registry.create_adapter(preview.provider, self._environment)
                self._budget.reserve(call_id, preview.estimate.cost_micro_usd)
                reserved = True
                requests = LlmRequestRepository(connection)
                requests.add_event(request_id, RequestState.QUEUED)
                requests.add_event(request_id, RequestState.TRANSMITTING)
        except BaseException as exc:
            if reserved:
                self._budget.release(call_id)  # nothing was sent
            if isinstance(exc, PolicyDeniedError):
                self._log_denial(spec, exc)
            raise
        return self._dispatch(adapter, preview, request_id, call_id)

    # ---- the same, one stage at a time

    def approve(self, spec: RequestSpec, approval: Approval) -> ApprovedRequest:
        """Record an approval. Nothing is sent, and the approval is now used up."""
        self._require_approval_object(approval)
        route = self._sendable_route(spec)
        try:
            with self._database.transaction(write=True) as connection:
                preview, request_id = self._record_approval(connection, spec, route, approval)
        except PolicyDeniedError as exc:
            self._log_denial(spec, exc)
            raise
        return ApprovedRequest(request_id, spec, preview.plan_id, preview.attempt)

    @staticmethod
    def _require_state(
        requests: LlmRequestRepository, approved: ApprovedRequest, state: RequestState
    ) -> int:
        """The estimate of the stored request, if it is this one and in this state."""
        stored = requests.stored_plan(approved.request_id)
        status = requests.status(approved.request_id)
        if stored is None or status is None or stored.plan_id != approved.plan_id:
            raise ApprovalError("This is not a request approved in this database")
        if status.state is not state:
            raise ApprovalError(
                f"Request {approved.request_id} is {status.state.value}, not {state.value}"
            )
        return stored.estimated_micro_usd

    def queue(self, approved: ApprovedRequest) -> None:
        """Set the budget aside. If it does not fit, the request is cancelled."""
        call_id = uuid.uuid4().hex
        reserved = False
        refusal: BudgetExceededError | None = None
        try:
            with self._database.transaction(write=True) as connection:
                requests = LlmRequestRepository(connection)
                amount = self._require_state(requests, approved, RequestState.APPROVED)
                try:
                    self._budget.reserve(call_id, amount)
                    reserved = True
                except BudgetExceededError as exc:
                    refusal = exc
                    requests.add_event(
                        approved.request_id,
                        RequestState.CANCELLED,
                        "the budget does not cover its worst-case cost",
                    )
                else:
                    requests.add_event(approved.request_id, RequestState.QUEUED)
        except BaseException:
            if reserved:
                self._budget.release(call_id)
            raise
        if refusal is not None:
            raise refusal
        self._reservations[approved.request_id] = call_id

    def transmit(self, approved: ApprovedRequest) -> LLMResponse:
        """Check everything again and send a queued request.

        The check and the change to "transmitting" are one write transaction, so a
        permission withdrawn before it commits always stops the request, which is
        then cancelled. One withdrawn afterwards is too late: **a request that has
        started transmitting cannot be recalled.**
        """
        call_id = self._reservations.get(approved.request_id)
        if call_id is None:
            raise ApprovalError(f"This gateway has not queued request {approved.request_id}")
        refusal: LlmError | None = None
        with self._database.transaction(write=True) as connection:
            requests = LlmRequestRepository(connection)
            self._require_state(requests, approved, RequestState.QUEUED)
            try:
                route = self._sendable_route(approved.spec)
                preview = self._build(connection, approved.spec, route, approved.attempt)
                if preview.plan_id != approved.plan_id:
                    raise ApprovalError(
                        "What would be sent has changed since it was approved. The request "
                        "is cancelled; preview it again."
                    )
                adapter = self._registry.create_adapter(preview.provider, self._environment)
            except LlmError as exc:
                refusal = exc
                requests.add_event(
                    approved.request_id, RequestState.CANCELLED, self._why_cancelled(exc)
                )
            else:
                requests.add_event(approved.request_id, RequestState.TRANSMITTING)
        del self._reservations[approved.request_id]
        if refusal is not None:
            self._budget.release(call_id)  # nothing was sent
            if isinstance(refusal, PolicyDeniedError):
                self._log_denial(approved.spec, refusal)
            raise refusal
        return self._dispatch(adapter, preview, approved.request_id, call_id)

    @staticmethod
    def _why_cancelled(error: LlmError) -> str:
        """Record IDs and fixed wording only."""
        if isinstance(error, PolicyDeniedError):
            reasons = "; ".join(str(denial) for denial in error.denials)
            return f"no longer permitted before transmission: {reasons}"[:1000]
        return f"stopped before transmission: {type(error).__name__}"

    def cancel(self, approved: ApprovedRequest, reason: ReasonGiven) -> None:
        """Withdraw a request that has not started transmitting."""
        with self._database.transaction(write=True) as connection:
            requests = LlmRequestRepository(connection)
            if requests.stored_plan(approved.request_id) is None:
                raise ApprovalError("This is not a request approved in this database")
            cancel_in(connection, approved.request_id, reason.reason)
        call_id = self._reservations.pop(approved.request_id, None)
        if call_id is not None:
            self._budget.release(call_id)

    @staticmethod
    def _require_match(preview: RequestPreview, approval: Approval) -> None:
        if approval.plan_id != preview.plan_id:
            raise ApprovalError(
                "The approval does not match what would be sent now. The data, a permission, "
                "the settings or the price changed, or the approval was already used. "
                "Preview the request again."
            )
        if approval.cost_micro_usd != preview.estimate.cost_micro_usd:
            raise ApprovalError("The approved cost is not the estimated cost of this request")

    def _dispatch(
        self, adapter: ProviderAdapter, preview: RequestPreview, request_id: int, call_id: str
    ) -> LLMResponse:
        keys = self._known_keys()
        started = time.monotonic()

        def elapsed() -> int:
            return int((time.monotonic() - started) * 1000)

        failure: tuple[ErrorKind, bool] | None = None
        raw: object = None
        try:
            raw = adapter.send(preview.request, timeout_seconds=preview.timeout_seconds)
        except ProviderFailure as exc:
            known = isinstance(exc.kind, ErrorKind)
            failure = (
                exc.kind if known else ErrorKind.PROVIDER_ERROR,
                bool(exc.may_have_been_processed),
            )
        except Exception:
            # The library's message is dropped: it may repeat the key or the request.
            failure = (ErrorKind.PROVIDER_ERROR, True)
        except BaseException:
            self._finish(
                call_id,
                request_id,
                ExecutionOutcome("interrupted", True, elapsed(), error_kind=ErrorKind.INTERRUPTED),
            )
            raise

        result = None if failure else self._checked(raw)
        if failure is None and result is None:
            failure = (ErrorKind.INVALID_RESPONSE, True)
        if failure is not None or result is None:
            kind, processed = failure or (ErrorKind.INVALID_RESPONSE, True)
            outcome = ExecutionOutcome("failed", processed, elapsed(), error_kind=kind)
            self._finish(call_id, request_id, outcome)
            raise ProviderCallError(
                kind.value, may_have_been_processed=processed, request_id=request_id
            )

        text = redact(result.text, keys)
        model = redact(result.model, keys)
        provider_request_id = result.request_id
        if provider_request_id is not None and contains_key(provider_request_id, keys):
            provider_request_id = None
        error: ErrorKind | None = None
        if result.model != preview.model:
            error = ErrorKind.MODEL_MISMATCH
        elif result.stop_reason is not StopReason.COMPLETED:
            error = _STOP_ERRORS[result.stop_reason]
        elif not text.strip():
            error = ErrorKind.INVALID_RESPONSE
        computed = self._computed_cost(preview, result.usage)
        if error is ErrorKind.MODEL_MISMATCH:
            computed = None  # another model's price is unknown: keep the whole reservation
        if computed is not None and computed > preview.estimate.cost_micro_usd:
            logger.warning("LLM request %d cost more than its estimate", request_id)
        self._finish(
            call_id,
            request_id,
            ExecutionOutcome(
                status="succeeded" if error is None else "failed",
                may_have_been_processed=True,
                latency_ms=elapsed(),
                error_kind=error,
                stop_reason=result.stop_reason,
                model_reported=model,
                provider_request_id=provider_request_id,
                usage=result.usage,
                computed_micro_usd=computed,
                response_sha256=sha256_text(text),
            ),
        )
        if error is not None:
            raise ProviderCallError(
                error.value, may_have_been_processed=True, request_id=request_id
            )
        return LLMResponse(
            request_id=request_id,
            provider=preview.provider,
            provider_kind=preview.provider_kind,
            model=preview.model,
            task=preview.task,
            text=text,
            usage=result.usage,
            provider_request_id=provider_request_id,
            estimated_micro_usd=preview.estimate.cost_micro_usd,
            computed_micro_usd=computed,
            latency_ms=elapsed(),
            evidence_ids=tuple(e.evidence_id for e in preview.evidence),
            keyword_ids=tuple(k.keyword_id for k in preview.keywords),
        )

    @staticmethod
    def _checked(raw: object) -> ProviderResult | None:
        """Validate again: an adapter is not trusted to have built a valid result."""
        if type(raw) is not ProviderResult:
            return None
        try:
            return ProviderResult.model_validate(raw.model_dump(warnings=False), strict=True)
        except Exception:  # however it is malformed, it is not a result
            return None

    @staticmethod
    def _computed_cost(preview: RequestPreview, usage: Usage) -> int | None:
        """From reported usage only. An unreported count is never assumed to be zero."""
        if usage.input_tokens is None or usage.output_tokens is None:
            return None
        return token_cost(usage.input_tokens, usage.output_tokens, preview.price)

    def _finish(self, call_id: str, request_id: int, outcome: ExecutionOutcome) -> None:
        # After a call the reservation is never released; without usage it stays in full.
        try:
            self._budget.settle(call_id, outcome.computed_micro_usd)
        finally:
            self._log.finish(request_id, outcome)
        logger.info(
            "LLM request %d finished: %s%s",
            request_id,
            outcome.status,
            f" ({outcome.error_kind.value})" if outcome.error_kind else "",
        )
