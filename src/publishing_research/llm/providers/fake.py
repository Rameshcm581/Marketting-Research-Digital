"""A deterministic offline provider. It runs no model and uses no network.

Its answers are placeholders that prove the pipeline works. They say nothing
about any market. The ways it can misbehave are a fixed list: it cannot be given
code to run, so it cannot be turned into a way of sending something.
"""

from enum import StrEnum

from pydantic import SecretStr

from publishing_research.domain.llm import (
    ErrorKind,
    ProviderRequest,
    ProviderResult,
    StopReason,
    Usage,
)
from publishing_research.domain.llm_payload import canonical_json, sha256_text
from publishing_research.llm.providers.base import ProviderAdapter, ProviderFailure

FAKE_PROVIDER_ID = "fake"
FAKE_MODEL_ID = "fake-model-1"


class FakeBehaviour(StrEnum):
    SUCCEED = "succeed"
    # answers that are not a usable result
    REFUSE = "refuse"
    TRUNCATE = "truncate"
    BLOCK = "block"
    STOP_ERROR = "stop_error"
    EMPTY = "empty"
    WRONG_MODEL = "wrong_model"
    MALFORMED = "malformed"
    NOT_A_RESULT = "not_a_result"
    # usage
    MISSING_USAGE = "missing_usage"
    PARTIAL_USAGE = "partial_usage"
    OVERRUN = "overrun"
    # failures
    AUTHENTICATION = "authentication"
    PERMISSION = "permission"
    INVALID_REQUEST = "invalid_request"
    RATE_LIMIT = "rate_limit"
    OVERLOADED = "overloaded"
    TIMEOUT = "timeout"
    CONNECTION = "connection"
    # badly behaved libraries
    CRASH = "crash"  # an unexpected error whose message repeats the key and request
    INTERRUPT = "interrupt"
    LEAK_KEY = "leak_key"  # a result that repeats the key


_FAILURES = {
    # behaviour: (kind, may have been processed)
    FakeBehaviour.AUTHENTICATION: (ErrorKind.AUTHENTICATION, False),
    FakeBehaviour.PERMISSION: (ErrorKind.PERMISSION, False),
    FakeBehaviour.INVALID_REQUEST: (ErrorKind.INVALID_REQUEST, False),
    FakeBehaviour.RATE_LIMIT: (ErrorKind.RATE_LIMIT, False),
    FakeBehaviour.OVERLOADED: (ErrorKind.OVERLOADED, True),
    FakeBehaviour.TIMEOUT: (ErrorKind.TIMEOUT, True),
    FakeBehaviour.CONNECTION: (ErrorKind.CONNECTION, True),
}
_STOPS = {
    FakeBehaviour.REFUSE: StopReason.REFUSED,
    FakeBehaviour.TRUNCATE: StopReason.TRUNCATED,
    FakeBehaviour.BLOCK: StopReason.BLOCKED,
    FakeBehaviour.STOP_ERROR: StopReason.ERROR,
}


def _tokens(text: str) -> int:
    """An arbitrary, repeatable figure. It is not a tokeniser."""
    return len(text.encode("utf-8")) // 4 + 1


class FakeProvider(ProviderAdapter):
    def __init__(
        self,
        behaviour: FakeBehaviour = FakeBehaviour.SUCCEED,
        *,
        api_key: SecretStr | None = None,
    ) -> None:
        self.behaviour = behaviour
        self._api_key = api_key
        self.received: list[ProviderRequest] = []
        self.timeouts: list[int] = []

    def __repr__(self) -> str:
        return f"FakeProvider(behaviour={self.behaviour.value!r})"

    def send(self, request: ProviderRequest, *, timeout_seconds: int) -> ProviderResult:
        self.received.append(request)
        self.timeouts.append(timeout_seconds)
        behaviour = self.behaviour
        key = self._api_key.get_secret_value() if self._api_key else "no-key"
        if behaviour in _FAILURES:
            kind, processed = _FAILURES[behaviour]
            raise ProviderFailure(kind, may_have_been_processed=processed)
        if behaviour is FakeBehaviour.CRASH:
            raise RuntimeError(f"library error key={key} request={request.user_prompt}")
        if behaviour is FakeBehaviour.INTERRUPT:
            raise KeyboardInterrupt
        if behaviour is FakeBehaviour.NOT_A_RESULT:
            return {"text": "not a result object"}  # type: ignore[return-value]
        if behaviour is FakeBehaviour.MALFORMED:
            return ProviderResult.model_construct(
                text="x",
                model=request.model,
                stop_reason=StopReason.COMPLETED,
                usage=Usage.model_construct(input_tokens=-1, output_tokens=1),
                request_id=None,
            )

        digest = sha256_text(canonical_json(request.model_dump(mode="json")))
        text = (
            "FAKE RESPONSE. No model was used and this says nothing about any market. "
            f"Request {digest[:16]}."
        )
        request_id = f"fake-{digest[:24]}"
        if behaviour is FakeBehaviour.LEAK_KEY:
            text, request_id = f"{text} key={key}", key
        usage = Usage(
            input_tokens=_tokens(request.system_instructions + request.user_prompt),
            output_tokens=_tokens(text),
        )
        if behaviour is FakeBehaviour.MISSING_USAGE:
            usage = Usage()
        elif behaviour is FakeBehaviour.PARTIAL_USAGE:
            usage = Usage(input_tokens=usage.input_tokens)
        elif behaviour is FakeBehaviour.OVERRUN:
            usage = Usage(input_tokens=100_000_000, output_tokens=100_000_000)
        return ProviderResult(
            text="  " if behaviour is FakeBehaviour.EMPTY else text,
            model="some-other-model" if behaviour is FakeBehaviour.WRONG_MODEL else request.model,
            stop_reason=_STOPS.get(behaviour, StopReason.COMPLETED),
            usage=usage,
            request_id=request_id,
        )
