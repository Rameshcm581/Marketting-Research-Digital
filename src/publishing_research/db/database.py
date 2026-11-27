"""SQLite connections and transaction boundaries."""

import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from publishing_research.db.migrator import (
    MIGRATIONS_DIR,
    apply_migrations,
    discover_migrations,
    pending_migrations,
)
from publishing_research.errors import DatabaseError

_BUSY_TIMEOUT_SECONDS = 5.0


class Database:
    def __init__(self, path: Path, migrations_dir: Path = MIGRATIONS_DIR) -> None:
        self.path = Path(path)
        self._migrations_dir = migrations_dir

    def _connect(self) -> sqlite3.Connection:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        # isolation_level=None: transactions are started explicitly in transaction().
        connection = sqlite3.connect(self.path, timeout=_BUSY_TIMEOUT_SECONDS, isolation_level=None)
        try:
            connection.row_factory = sqlite3.Row
            connection.execute("PRAGMA foreign_keys = ON")
            # Without this, INSERT OR REPLACE deletes rows without firing delete triggers.
            connection.execute("PRAGMA recursive_triggers = ON")
            connection.execute("PRAGMA journal_mode = WAL")
            # Deleted and replaced content is overwritten with zeros. SQLite's own
            # default depends on how it was built.
            connection.execute("PRAGMA secure_delete = ON")
        except sqlite3.Error:
            connection.close()
            raise
        return connection

    @contextmanager
    def transaction(self, *, write: bool = False) -> Iterator[sqlite3.Connection]:
        """One unit of work: commit on success, roll back on any failure."""
        try:
            connection = self._connect()
        except (sqlite3.Error, OSError) as exc:
            raise DatabaseError(f"Cannot open database {self.path}: {exc}") from exc
        try:
            connection.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            yield connection
            connection.execute("COMMIT")
        except (sqlite3.Error, OverflowError) as exc:  # OverflowError: an oversized ID
            raise DatabaseError(f"Database operation failed: {exc}") from exc
        finally:
            if connection.in_transaction:
                connection.execute("ROLLBACK")
            connection.close()

    def compact(self) -> bool:
        """Rewrite the database file and empty the write-ahead log, so that deleted
        text does not stay in either. It cannot reach backups or the disk itself.

        False if it could not be completed, for example because another program has
        the database open. It is safe to try again.
        """
        try:
            connection = self._connect()
        except (sqlite3.Error, OSError) as exc:
            raise DatabaseError(f"Cannot open database {self.path}: {exc}") from exc
        try:
            connection.execute("VACUUM")
            busy = connection.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()[0]
        except sqlite3.OperationalError:  # locked, or no room for the rewritten file
            return False
        except sqlite3.Error as exc:
            raise DatabaseError(f"Database operation failed: {exc}") from exc
        finally:
            connection.close()
        return bool(busy == 0)

    def migrate(self) -> list[int]:
        """Create or upgrade the schema. Returns the versions applied."""
        migrations = discover_migrations(self._migrations_dir)
        with self.transaction(write=True) as connection:
            return apply_migrations(connection, migrations)

    def check_ready(self) -> None:
        """Fail with a helpful message unless the schema is current. Creates nothing."""
        hint = "Run 'pr-assistant init-db' first."
        if not self.path.is_file():
            raise DatabaseError(f"Database {self.path} does not exist. {hint}")
        migrations = discover_migrations(self._migrations_dir)
        with self.transaction() as connection:
            if pending_migrations(connection, migrations):
                raise DatabaseError(f"Database {self.path} is not up to date. {hint}")
