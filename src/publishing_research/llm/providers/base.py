"""What every adapter must do.

An adapter is given a finished request and nothing else: no database, no records
and no choice about what is sent. It makes **one** attempt, never retries, never
changes model, and reports failures only as a ProviderFailure.
"""

from abc import ABC, abstractmethod

from publishing_research.domain.llm import ErrorKind, ProviderRequest, ProviderResult


class ProviderFailure(Exception):
    """A failure with no free text, so that request data and keys cannot travel in it."""

    def __init__(self, kind: ErrorKind, *, may_have_been_processed: bool = True) -> None:
        super().__init__(kind.value)
        self.kind = kind
        self.may_have_been_processed = may_have_been_processed


class ProviderAdapter(ABC):
    @abstractmethod
    def send(self, request: ProviderRequest, *, timeout_seconds: int) -> ProviderResult:
        """One attempt. Raise ProviderFailure if there is no result."""
