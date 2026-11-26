"""Shared model settings and reusable field validators."""

import re
import unicodedata
from datetime import date, datetime
from typing import Annotated, Any

import pycountry
from pydantic import AfterValidator, BaseModel, BeforeValidator, ConfigDict

WORLDWIDE = "WW"


class DomainModel(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", str_strip_whitespace=True)


def _has_control_characters(value: str) -> bool:
    # isprintable() is a fast first pass: printable text has no control characters.
    # It is also False for some harmless characters, so those are checked one by one.
    return not value.isprintable() and any(
        unicodedata.category(char) in {"Cc", "Cs"} and char not in "\n\r\t" for char in value
    )


def normalise_line(value: str) -> str:
    """Return NFC text on one line with single spaces; reject control characters."""
    collapsed = " ".join(unicodedata.normalize("NFC", value).split())
    # split() has already removed newlines and tabs.
    if _has_control_characters(collapsed):
        raise ValueError("must not contain control characters")
    return collapsed


def _check_block(value: str) -> str:
    """Multi-line text may contain newlines and tabs, but no other control characters."""
    if _has_control_characters(value.replace("\n", "").replace("\r", "").replace("\t", "")):
        raise ValueError("must not contain control characters")
    return value


def _blank_to_none(value: Any) -> Any:
    return None if isinstance(value, str) and not value.strip() else value


_ISO_DATE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")


def parse_iso_date(value: str) -> date:
    """Accept YYYY-MM-DD only; never timestamps or ambiguous day/month orders."""
    if not _ISO_DATE.fullmatch(value):
        raise ValueError("must be a date written as YYYY-MM-DD")
    try:
        return date.fromisoformat(value)
    except ValueError as exc:
        raise ValueError(f"is not a real calendar date: {exc}") from exc


def require_iso_date(value: Any) -> Any:
    """For new input. Pydantic alone would read "0" or a number as a Unix timestamp."""
    if value is None or (isinstance(value, date) and not isinstance(value, datetime)):
        return value
    if isinstance(value, str):
        return parse_iso_date(value.strip())
    raise ValueError("must be a date written as YYYY-MM-DD")


def length(maximum: int, minimum: int = 1) -> AfterValidator:
    """Length limit applied to the value after earlier validators have normalised it."""

    def check(value: str) -> str:
        if not minimum <= len(value) <= maximum:
            raise ValueError(f"must be {minimum} to {maximum} characters long")
        return value

    return AfterValidator(check)


SINGLE_LINE = AfterValidator(normalise_line)
TEXT_BLOCK = AfterValidator(_check_block)
BLANK_TO_NONE = BeforeValidator(_blank_to_none)


def _country_code(value: str) -> str:
    code = value.upper()
    if code == WORLDWIDE:
        return code
    if code == "UK":
        raise ValueError("use the ISO code 'GB' for the United Kingdom")
    if len(code) != 2 or pycountry.countries.get(alpha_2=code) is None:
        raise ValueError(
            "must be an ISO 3166-1 alpha-2 country code such as 'US', or 'WW' for worldwide"
        )
    return code


def _language_tag(value: str) -> str:
    language, separator, region = value.replace("_", "-").partition("-")
    language = language.lower()
    if len(language) != 2 or pycountry.languages.get(alpha_2=language) is None:
        raise ValueError("must start with an ISO 639-1 language code such as 'en'")
    if not separator:
        return language
    region = region.upper()
    if len(region) != 2 or pycountry.countries.get(alpha_2=region) is None:
        raise ValueError("region must be an ISO country code, as in 'en-GB'")
    return f"{language}-{region}"


CountryCode = Annotated[str, AfterValidator(_country_code)]
LanguageTag = Annotated[str, AfterValidator(_language_tag)]
