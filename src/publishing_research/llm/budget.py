"""The budget the gateway must reserve from before every call.

This is the interface. The durable ledger shared by every research database is a
later step. Until it exists, real providers are unavailable, whatever budget object
is supplied.
"""

import threading
from typing import Protocol

from publishing_research.errors import BudgetExceededError


class BudgetGate(Protocol):
    @property
    def limit_micro_usd(self) -> int: ...

    def remaining_micro_usd(self) -> int: ...

    def reserve(self, call_id: str, amount_micro_usd: int) -> None:
        """Set money aside before a call, atomically, or raise BudgetExceededError."""

    def settle(self, call_id: str, actual_micro_usd: int | None) -> None:
        """Replace the reservation with the actual cost. None keeps the reservation."""

    def release(self, call_id: str) -> None:
        """Give a reservation back. Only for a call that was never sent."""


class InMemoryBudget:
    """For offline use and tests. It is forgotten when the program ends."""

    def __init__(self, limit_micro_usd: int) -> None:
        if limit_micro_usd < 0:
            raise ValueError("a budget cannot be negative")
        self.limit_micro_usd = limit_micro_usd
        self._committed: dict[str, int] = {}
        self._open: set[str] = set()
        self._lock = threading.Lock()

    def committed_micro_usd(self) -> int:
        with self._lock:
            return sum(self._committed.values())

    def remaining_micro_usd(self) -> int:
        return self.limit_micro_usd - self.committed_micro_usd()

    def reserve(self, call_id: str, amount_micro_usd: int) -> None:
        if amount_micro_usd < 0:
            raise ValueError("a reservation cannot be negative")
        with self._lock:
            if call_id in self._committed:
                raise BudgetExceededError("This call already has a budget reservation")
            if sum(self._committed.values()) + amount_micro_usd > self.limit_micro_usd:
                raise BudgetExceededError(
                    "The worst-case cost of this request does not fit in the remaining budget"
                )
            self._committed[call_id] = amount_micro_usd
            self._open.add(call_id)

    def settle(self, call_id: str, actual_micro_usd: int | None) -> None:
        with self._lock:
            self._close(call_id)
            if actual_micro_usd is not None:
                self._committed[call_id] = actual_micro_usd

    def release(self, call_id: str) -> None:
        with self._lock:
            self._close(call_id)
            del self._committed[call_id]

    def _close(self, call_id: str) -> None:
        if call_id not in self._open:
            raise ValueError("there is no open reservation for this call")
        self._open.remove(call_id)
