"""Repositories translate between rows and domain models.

Each takes an open connection; the calling service controls the transaction.
"""

import sqlite3
from datetime import UTC, datetime
from typing import Any

from pydantic import BaseModel, ValidationError

from publishing_research.errors import DatabaseError


def to_model[ModelT: BaseModel](model: type[ModelT], row: sqlite3.Row, **extra: Any) -> ModelT:
    try:
        return model.model_validate({**dict(row), **extra})
    except ValidationError as exc:
        raise DatabaseError(f"A stored {model.__name__} record is invalid: {exc}") from exc


def insert_row(
    connection: sqlite3.Connection,
    table: str,
    values: dict[str, Any],
    *,
    timestamp_column: str = "created_at",
) -> int:
    """Insert one row, stamping the current time, and return its ID.

    Table and column names come from repository code and model fields, never from
    user input. Values are always bound as parameters.
    """
    values = {**values, timestamp_column: datetime.now(UTC).isoformat()}
    columns = ", ".join(values)
    placeholders = ", ".join(f":{column}" for column in values)
    cursor = connection.execute(
        f"INSERT INTO {table} ({columns}) VALUES ({placeholders})",  # noqa: S608
        values,
    )
    assert cursor.lastrowid is not None  # noqa: S101
    return cursor.lastrowid
