"""Money in whole micro-dollars (1 USD = 1,000,000), so that no sum is a float.

An estimate is deliberately pessimistic. It is still an estimate: only the
provider's own billing shows what was charged.
"""

import re
from collections.abc import Sequence
from datetime import date

from pydantic import BaseModel, ConfigDict, Field

from publishing_research.errors import PricingError

MICRO = 1_000_000
MAX_PRICE_AGE_DAYS = 30
INPUT_OVERHEAD_TOKENS = 500  # message framing that is not part of the visible text
SAFETY_MARGIN_PERCENT = 20

_USD = re.compile(r"([0-9]{1,7})(?:\.([0-9]{1,6}))?")


def parse_usd(text: str) -> int:
    """'20.00' to micro-dollars. Signs, exponents and thousands separators are refused."""
    match = _USD.fullmatch(text)
    if match is None:
        raise ValueError("must be an amount in US dollars such as '20.00'")
    return int(match[1]) * MICRO + int((match[2] or "").ljust(6, "0"))


def format_usd(micro_usd: int) -> str:
    sign = "-" if micro_usd < 0 else ""
    dollars, rest = divmod(abs(micro_usd), MICRO)
    return f"{sign}${dollars}.{rest:06d}"


class PriceEntry(BaseModel):
    """The highest rate that can apply to a request this application may send."""

    model_config = ConfigDict(frozen=True, extra="forbid", strict=True)

    input_micro_usd_per_million: int = Field(gt=0)
    output_micro_usd_per_million: int = Field(gt=0)
    valid_from: date
    valid_until: date | None = None
    verified_on: date
    source: str = Field(min_length=1)  # where the price was read

    def covers(self, day: date) -> bool:
        return self.valid_from <= day and (self.valid_until is None or day <= self.valid_until)


class CostEstimate(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", strict=True)

    input_tokens: int = Field(ge=0)  # an upper bound, not a count
    output_tokens: int = Field(ge=0)  # the most the request allows
    cost_micro_usd: int = Field(ge=0)  # includes the safety margin


def select_price(prices: Sequence[PriceEntry], today: date) -> PriceEntry:
    """The one price in force today. Missing, doubled, stale or future-dated: refuse."""
    current = [price for price in prices if price.covers(today)]
    if len(current) != 1:
        problem = "no price entry covers" if not current else "more than one price entry covers"
        raise PricingError(f"Cannot estimate the cost: {problem} {today.isoformat()}")
    age = (today - current[0].verified_on).days
    if not 0 <= age <= MAX_PRICE_AGE_DAYS:
        raise PricingError(
            f"Cannot estimate the cost: the price was verified on "
            f"{current[0].verified_on.isoformat()}; it must be verified within the last "
            f"{MAX_PRICE_AGE_DAYS} days"
        )
    return current[0]


def _divide_up(value: int, divisor: int) -> int:
    return -(-value // divisor)


def token_cost(input_tokens: int, output_tokens: int, price: PriceEntry) -> int:
    """Micro-dollars for these token counts, rounded up."""
    total = (
        input_tokens * price.input_micro_usd_per_million
        + output_tokens * price.output_micro_usd_per_million
    )
    return _divide_up(total, MICRO)


def input_token_bound(*texts: str) -> int:
    """A token is at least one byte, so the byte count bounds the number of tokens."""
    return sum(len(text.encode("utf-8")) for text in texts) + INPUT_OVERHEAD_TOKENS


def worst_case(input_tokens: int, output_tokens: int, price: PriceEntry) -> CostEstimate:
    cost = token_cost(input_tokens, output_tokens, price)
    return CostEstimate(
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        cost_micro_usd=_divide_up(cost * (100 + SAFETY_MARGIN_PERCENT), 100),
    )
