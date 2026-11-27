"""Language-model settings from a TOML file. Everything is off until switched on.

There is no setting for retries or for an API key, and the two settings that
would weaken a safeguard accept only the safe value.
"""

import re
import tomllib
from pathlib import Path
from typing import Annotated

from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    StrictBool,
    ValidationError,
    field_validator,
)

from publishing_research.domain.llm import Identifier, LlmTask
from publishing_research.domain.money import parse_usd
from publishing_research.errors import LlmConfigurationError

_POSITION = re.compile(r"\(at line \d+, column \d+\)")


def _amount(value: str) -> str:
    parse_usd(value)
    return value


class _Settings(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", hide_input_in_errors=True)


class ProviderSettings(_Settings):
    enabled: StrictBool = False


class TaskRoute(_Settings):
    provider: Identifier
    model: Identifier


class FallbackSettings(_Settings):
    enabled: StrictBool = False

    @field_validator("enabled")
    @classmethod
    def _never(cls, value: bool) -> bool:
        if value:
            raise ValueError("automatic fallback is not supported; it must be false")
        return value


class BudgetSettings(_Settings):
    monthly_usd: Annotated[str, Field(strict=True), AfterValidator(_amount)] = "20.00"
    require_approval: StrictBool = True

    @field_validator("require_approval")
    @classmethod
    def _always(cls, value: bool) -> bool:
        if not value:
            raise ValueError("approval cannot be switched off; it must be true")
        return value

    @property
    def monthly_micro_usd(self) -> int:
        return parse_usd(self.monthly_usd)


class LimitSettings(_Settings):
    timeout_seconds: int = Field(default=60, ge=1, le=600, strict=True)
    max_output_tokens: int = Field(default=2_000, ge=1, le=100_000, strict=True)


class LlmConfig(_Settings):
    enabled: StrictBool = False
    providers: dict[str, ProviderSettings] = Field(default_factory=dict)
    tasks: dict[LlmTask, TaskRoute] = Field(default_factory=dict)
    fallback: FallbackSettings = FallbackSettings()
    budget: BudgetSettings = BudgetSettings()
    limits: LimitSettings = LimitSettings()


def parse_llm_config(text: str) -> LlmConfig:
    """Errors name the setting, never its value: a key may have been pasted by mistake."""
    problem = None
    try:
        document = tomllib.loads(text)
    except tomllib.TOMLDecodeError as exc:
        position = _POSITION.search(str(exc))
        problem = f"it is not valid TOML {position[0] if position else ''}".strip()
    if problem is None:
        if set(document) - {"llm"}:
            problem = "only an [llm] table is allowed"
        else:
            try:
                return LlmConfig.model_validate(document.get("llm", {}))
            except ValidationError as exc:
                items = exc.errors(include_url=False, include_input=False, include_context=False)
                problem = "; ".join(
                    f"llm.{'.'.join(str(part) for part in item['loc'])}: {item['msg']}"
                    for item in items
                )
                if any(item["type"] == "extra_forbidden" for item in items):
                    problem += ". API keys are read from environment variables only"
    # Raised outside "except", so the original error and its input do not travel with it.
    raise LlmConfigurationError(f"Invalid LLM configuration: {problem}")


def load_llm_config(path: Path) -> LlmConfig:
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        raise LlmConfigurationError(f"Cannot read the LLM configuration file {path}") from None
    return parse_llm_config(text)
