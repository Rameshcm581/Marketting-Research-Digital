"""Expected application failures. Interfaces show these without a traceback."""

from collections.abc import Sequence
from dataclasses import dataclass


class ResearchAssistantError(Exception):
    """Base class for all expected application errors."""


class ConfigurationError(ResearchAssistantError):
    """Settings are missing or invalid."""


class InputError(ResearchAssistantError):
    """A request or input file cannot be accepted."""


@dataclass(frozen=True)
class RowError:
    """One problem in an import file. `row` counts as a spreadsheet does, from 1."""

    message: str
    row: int | None = None
    column: str | None = None

    def __str__(self) -> str:
        where = [f"row {self.row}"] if self.row is not None else []
        if self.column:
            where.append(f"column '{self.column}'")
        return f"{', '.join(where)}: {self.message}" if where else self.message


class ImportRejectedError(InputError):
    """An import file failed validation. Nothing was written."""

    def __init__(self, errors: Sequence[RowError]) -> None:
        self.errors = tuple(errors)
        shown = "; ".join(str(error) for error in self.errors[:5])
        more = f"; and {len(self.errors) - 5} more" if len(self.errors) > 5 else ""
        super().__init__(f"Import rejected, nothing was written: {shown}{more}")


class NotFoundError(ResearchAssistantError):
    """A requested record does not exist."""


class DuplicateError(ResearchAssistantError):
    """A record with the same unique value already exists."""


class DatabaseError(ResearchAssistantError):
    """The database cannot be used or rejected an operation."""


class MigrationError(DatabaseError):
    """The schema cannot be migrated safely."""


class LlmError(ResearchAssistantError):
    """A request to a language model was refused or failed."""


class LlmConfigurationError(LlmError, ConfigurationError):
    """The language-model settings or provider registry are invalid."""


@dataclass(frozen=True)
class Denial:
    """One reason a request may not be sent. It names records, never their content."""

    item: str
    reason: str

    def __str__(self) -> str:
        return f"{self.item}: {self.reason}"


class PolicyDeniedError(LlmError):
    """At least one part of a request is not permitted, so none of it may be sent."""

    def __init__(self, denials: Sequence[Denial]) -> None:
        self.denials = tuple(denials)
        shown = "; ".join(str(denial) for denial in self.denials[:10])
        more = f"; and {len(self.denials) - 10} more" if len(self.denials) > 10 else ""
        super().__init__(f"Not permitted, nothing was sent: {shown}{more}")


class ApprovalError(LlmError):
    """There is no approval that matches exactly what would be sent."""


class PricingError(LlmError):
    """No current, recently verified price is recorded for a model."""


class BudgetExceededError(LlmError):
    """The worst-case cost does not fit in the remaining budget."""


class ProviderCallError(LlmError):
    """A provider call failed. The message never repeats the provider's own text."""

    def __init__(self, kind: str, *, may_have_been_processed: bool, request_id: int) -> None:
        self.kind = kind
        self.may_have_been_processed = may_have_been_processed
        self.request_id = request_id
        processed = "may have been processed" if may_have_been_processed else "was not processed"
        super().__init__(
            f"The provider call failed ({kind}); the request {processed}. "
            f"It was not retried. See request {request_id}."
        )
