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
