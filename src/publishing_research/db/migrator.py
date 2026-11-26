"""Ordered, checksummed, all-or-nothing schema migrations."""

import hashlib
import logging
import re
import sqlite3
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from publishing_research.errors import MigrationError

logger = logging.getLogger(__name__)

MIGRATIONS_DIR = Path(__file__).parent / "migrations"
_FILE_NAME = re.compile(r"(\d{4})_([a-z0-9_]+)\.sql")
_COMMENTS = re.compile(r"--[^\n]*|/\*.*?\*/", re.DOTALL)
_TRANSACTION_WORDS = {"BEGIN", "COMMIT", "END", "ROLLBACK", "SAVEPOINT", "RELEASE"}


@dataclass(frozen=True)
class Migration:
    version: int
    name: str
    sql: str

    @property
    def checksum(self) -> str:
        return hashlib.sha256(self.sql.encode("utf-8")).hexdigest()


def discover_migrations(directory: Path = MIGRATIONS_DIR) -> list[Migration]:
    migrations = []
    for path in sorted(directory.glob("*.sql")):
        match = _FILE_NAME.fullmatch(path.name)
        if match is None:
            raise MigrationError(f"Unexpected migration file name: {path.name}")
        migrations.append(Migration(int(match[1]), match[2], path.read_text(encoding="utf-8")))
    if [m.version for m in migrations] != list(range(1, len(migrations) + 1)):
        raise MigrationError("Migration versions must be numbered 1, 2, 3, ... without gaps")
    return migrations


def split_statements(sql: str) -> list[str]:
    """Split a script into statements, respecting strings, comments and triggers."""
    statements: list[str] = []
    start = 0
    for position, char in enumerate(sql):
        if char == ";" and sqlite3.complete_statement(sql[start : position + 1]):
            statements.append(sql[start : position + 1].strip())
            start = position + 1
    if _COMMENTS.sub("", sql[start:]).strip():
        raise MigrationError("Migration ends with an incomplete statement")
    for statement in statements:
        words = _COMMENTS.sub(" ", statement).split()
        if words and words[0].rstrip(";").upper() in _TRANSACTION_WORDS:
            raise MigrationError("Migrations must not manage transactions themselves")
    return statements


def pending_migrations(
    connection: sqlite3.Connection, migrations: list[Migration]
) -> list[Migration]:
    """Verify the applied history and return what is still to be applied. Read-only."""
    has_table = connection.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'schema_migrations'"
    ).fetchone()
    if not has_table:
        return list(migrations)
    applied = connection.execute(
        "SELECT version, checksum FROM schema_migrations ORDER BY version"
    ).fetchall()
    if len(applied) > len(migrations):
        raise MigrationError("The database is newer than this version of the application")
    for index, (version, checksum) in enumerate(applied):
        expected = migrations[index]
        if version != expected.version or checksum != expected.checksum:
            raise MigrationError(
                f"Applied migration {version} does not match the file shipped with the application"
            )
    return migrations[len(applied) :]


def apply_migrations(connection: sqlite3.Connection, migrations: list[Migration]) -> list[int]:
    """Apply pending migrations inside the caller's write transaction."""
    if not connection.in_transaction:
        raise MigrationError("Migrations must run inside a transaction")
    pending = pending_migrations(connection, migrations)
    connection.execute(
        "CREATE TABLE IF NOT EXISTS schema_migrations ("
        " version INTEGER PRIMARY KEY, name TEXT NOT NULL,"
        " checksum TEXT NOT NULL, applied_at TEXT NOT NULL) STRICT"
    )
    for migration in pending:
        try:
            for statement in split_statements(migration.sql):
                connection.execute(statement)
        except sqlite3.Error as exc:
            raise MigrationError(f"Migration {migration.version} failed: {exc}") from exc
        connection.execute(
            "INSERT INTO schema_migrations (version, name, checksum, applied_at)"
            " VALUES (?, ?, ?, ?)",
            (migration.version, migration.name, migration.checksum, datetime.now(UTC).isoformat()),
        )
        logger.info("Applied migration %04d_%s", migration.version, migration.name)
    return [m.version for m in pending]
