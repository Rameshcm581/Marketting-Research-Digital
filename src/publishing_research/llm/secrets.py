"""API keys come from environment variables only. They are never stored or printed."""

from collections.abc import Iterable, Mapping

from pydantic import SecretStr

from publishing_research.errors import LlmConfigurationError

MIN_KEY_LENGTH = 8
REDACTED = "[REDACTED]"


def read_key(env_name: str, environment: Mapping[str, str]) -> SecretStr | None:
    value = environment.get(env_name, "").strip()
    if not value:
        return None
    if len(value) < MIN_KEY_LENGTH:
        # Too short to be a key, and too short to be removed safely from other text.
        raise LlmConfigurationError(f"The value of {env_name} is too short to be an API key")
    return SecretStr(value)


def known_keys(env_names: Iterable[str], environment: Mapping[str, str]) -> tuple[SecretStr, ...]:
    """Every configured key of every provider, for keeping them out of text."""
    values = (environment.get(name, "").strip() for name in env_names)
    return tuple(SecretStr(value) for value in values if len(value) >= MIN_KEY_LENGTH)


def contains_key(text: str, keys: Iterable[SecretStr]) -> bool:
    return any(key.get_secret_value() in text for key in keys)


def redact(text: str, keys: Iterable[SecretStr]) -> str:
    for key in keys:
        text = text.replace(key.get_secret_value(), REDACTED)
    return text
