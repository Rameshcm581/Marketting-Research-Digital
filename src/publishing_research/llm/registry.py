"""Which providers and models exist, what they can do and what they cost.

Facts live here, in code. Settings can switch a registered provider on and choose
among its models; they cannot add one, change its endpoint or choose which
environment variable holds a key.
"""

import re
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from datetime import date

from pydantic import SecretStr

from publishing_research.domain.llm import LlmTask, ProviderKind
from publishing_research.domain.money import PriceEntry
from publishing_research.errors import LlmConfigurationError
from publishing_research.llm.providers.base import ProviderAdapter
from publishing_research.llm.providers.fake import FAKE_MODEL_ID, FAKE_PROVIDER_ID, FakeProvider
from publishing_research.llm.secrets import read_key

FAKE_KEY_VARIABLE = "FAKE_PROVIDER_API_KEY"
# Lifting this needs the durable budget ledger, and a deliberate code change.
REAL_PROVIDERS_UNAVAILABLE = (
    "Real providers are unavailable: the durable budget ledger has not been "
    "implemented. Nothing was sent."
)
_PROVIDER_ID = re.compile(r"[a-z][a-z0-9_]{0,39}")
_MODEL_ID = re.compile(r"[a-z0-9][a-z0-9_.-]{0,119}")
_KEY_VARIABLE = re.compile(r"[A-Z][A-Z0-9_]*_API_KEY")

AdapterFactory = Callable[[SecretStr | None], ProviderAdapter]


@dataclass(frozen=True)
class ModelSpec:
    model_id: str
    tasks: frozenset[LlmTask]
    prices: tuple[PriceEntry, ...]
    max_input_tokens: int
    max_output_tokens: int


@dataclass(frozen=True)
class ProviderSpec:
    provider_id: str
    kind: ProviderKind
    models: tuple[ModelSpec, ...]
    factory: AdapterFactory
    api_key_variable: str | None = None
    requires_api_key: bool = False


def _check(spec: ProviderSpec) -> None:
    def refuse(problem: str) -> None:
        raise LlmConfigurationError(f"Invalid provider registration: {problem}")

    if not _PROVIDER_ID.fullmatch(spec.provider_id):
        refuse("a provider ID must be a short lower-case name")
    if not isinstance(spec.kind, ProviderKind):
        refuse(f"{spec.provider_id} has an unknown kind")
    if not spec.models:
        refuse(f"{spec.provider_id} has no models")
    if len({model.model_id for model in spec.models}) != len(spec.models):
        refuse(f"{spec.provider_id} lists a model twice")
    for model in spec.models:
        if not _MODEL_ID.fullmatch(model.model_id):
            refuse(f"{spec.provider_id} has an invalid model ID")
        if not model.tasks or not model.prices:
            refuse(f"{model.model_id} needs at least one task and one price")
        if model.max_input_tokens <= 0 or model.max_output_tokens <= 0:
            refuse(f"{model.model_id} needs positive token limits")
    variable = spec.api_key_variable
    if variable is not None and not _KEY_VARIABLE.fullmatch(variable):
        refuse(f"{spec.provider_id}: a key variable name must end in _API_KEY")
    if spec.requires_api_key and variable is None:
        refuse(f"{spec.provider_id} needs a key but names no variable for it")
    if spec.kind is ProviderKind.EXTERNAL and not spec.requires_api_key:
        refuse(f"{spec.provider_id}: an external provider must require its own key")


class ProviderRegistry:
    def __init__(self, specs: Iterable[ProviderSpec]) -> None:
        self._specs: dict[str, ProviderSpec] = {}
        variables: set[str] = set()
        for spec in specs:
            _check(spec)
            if spec.provider_id in self._specs:
                raise LlmConfigurationError(
                    f"Invalid provider registration: {spec.provider_id} is registered twice"
                )
            if spec.api_key_variable is not None:
                # One key, one provider: a key is never given to another adapter.
                if spec.api_key_variable in variables:
                    raise LlmConfigurationError(
                        "Invalid provider registration: two providers share a key variable"
                    )
                variables.add(spec.api_key_variable)
            self._specs[spec.provider_id] = spec

    def __contains__(self, provider_id: object) -> bool:
        return provider_id in self._specs

    @property
    def provider_ids(self) -> tuple[str, ...]:
        return tuple(sorted(self._specs))

    @property
    def key_variables(self) -> tuple[str, ...]:
        return tuple(s.api_key_variable for s in self._specs.values() if s.api_key_variable)

    def provider(self, provider_id: str) -> ProviderSpec:
        spec = self._specs.get(provider_id)
        if spec is None:
            raise LlmConfigurationError("That provider is not registered")
        return spec

    def model(self, provider_id: str, model_id: str) -> ModelSpec:
        for model in self.provider(provider_id).models:
            if model.model_id == model_id:
                return model
        raise LlmConfigurationError(f"That model is not registered for {provider_id}")

    def create_adapter(self, provider_id: str, environment: Mapping[str, str]) -> ProviderAdapter:
        """Build one adapter with its own key. Only the gateway calls this."""
        spec = self.provider(provider_id)
        if spec.kind is not ProviderKind.OFFLINE:  # before any key is read
            raise LlmConfigurationError(REAL_PROVIDERS_UNAVAILABLE)
        key = None
        if spec.api_key_variable is not None:
            key = read_key(spec.api_key_variable, environment)
        if key is None and spec.requires_api_key:
            raise LlmConfigurationError(
                f"No API key for {provider_id}: set the environment variable "
                f"{spec.api_key_variable}"
            )
        adapter, failed = None, False
        try:
            adapter = spec.factory(key)
        except Exception:
            failed = True
        if failed or adapter is None:
            # Raised outside "except", so a library's message cannot travel with it.
            raise LlmConfigurationError(f"The adapter for {provider_id} could not be created")
        # "Offline" is a promise about the object itself, not a label anyone may claim.
        if type(adapter) is not FakeProvider or "send" in vars(adapter):
            raise LlmConfigurationError(
                f"{provider_id} is registered as offline but is not the built-in fake"
            )
        return adapter


def fake_provider_spec(today: date, *, factory: AdapterFactory | None = None) -> ProviderSpec:
    """The offline fake. Its prices are invented, so that cost handling can be exercised."""
    price = PriceEntry(
        input_micro_usd_per_million=1_000_000,
        output_micro_usd_per_million=2_000_000,
        valid_from=date.min,
        verified_on=today,
        source="invented for the offline fake provider",
    )
    model = ModelSpec(
        model_id=FAKE_MODEL_ID,
        tasks=frozenset(LlmTask),
        prices=(price,),
        max_input_tokens=200_000,
        max_output_tokens=8_000,
    )
    return ProviderSpec(
        provider_id=FAKE_PROVIDER_ID,
        kind=ProviderKind.OFFLINE,
        models=(model,),
        factory=factory or (lambda key: FakeProvider(api_key=key)),
        api_key_variable=FAKE_KEY_VARIABLE,
    )


def default_registry(today: date) -> ProviderRegistry:
    """What this version ships with: the fake and nothing else."""
    return ProviderRegistry([fake_provider_spec(today)])
