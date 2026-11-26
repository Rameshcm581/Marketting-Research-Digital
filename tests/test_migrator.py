from pathlib import Path

import pytest

from publishing_research.db.database import Database
from publishing_research.db.migrator import apply_migrations, discover_migrations, split_statements
from publishing_research.errors import DatabaseError, MigrationError

FIRST = "CREATE TABLE first (id INTEGER) STRICT;\n"
SECOND = "CREATE TABLE second (id INTEGER) STRICT;\n"


@pytest.fixture
def scripts(tmp_path: Path) -> Path:
    directory = tmp_path / "scripts"
    directory.mkdir()
    (directory / "0001_first.sql").write_text(FIRST)
    return directory


def tables(database: Database) -> set[str]:
    with database.transaction() as connection:
        rows = connection.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
        return {row[0] for row in rows}


def test_migrations_are_idempotent_and_incremental(tmp_path: Path, scripts: Path) -> None:
    database = Database(tmp_path / "m.db", scripts)
    assert database.migrate() == [1]
    assert database.migrate() == []
    (scripts / "0002_second.sql").write_text(SECOND)
    with pytest.raises(DatabaseError, match="not up to date"):
        database.check_ready()
    assert database.migrate() == [2]
    database.check_ready()
    assert {"first", "second", "schema_migrations"} <= tables(database)


def test_failure_applies_nothing_from_the_batch(tmp_path: Path, scripts: Path) -> None:
    (scripts / "0002_broken.sql").write_text(SECOND + "CREATE TABLE first (id INTEGER);")
    database = Database(tmp_path / "m.db", scripts)
    with pytest.raises(MigrationError, match="Migration 2 failed"):
        database.migrate()
    assert not tables(database) & {"first", "second", "schema_migrations"}


def test_edited_migration_is_detected(tmp_path: Path, scripts: Path) -> None:
    database = Database(tmp_path / "m.db", scripts)
    database.migrate()
    (scripts / "0001_first.sql").write_text(FIRST + "-- edited\n")
    with pytest.raises(MigrationError, match="does not match"):
        database.migrate()
    with pytest.raises(MigrationError, match="does not match"):
        database.check_ready()


def test_newer_database_is_refused(tmp_path: Path, scripts: Path) -> None:
    (scripts / "0002_second.sql").write_text(SECOND)
    database = Database(tmp_path / "m.db", scripts)
    database.migrate()
    (scripts / "0002_second.sql").unlink()
    with pytest.raises(MigrationError, match="newer"):
        database.migrate()


def test_check_ready_does_not_create_a_database(tmp_path: Path) -> None:
    database = Database(tmp_path / "absent" / "m.db")
    with pytest.raises(DatabaseError, match="init-db"):
        database.check_ready()
    assert not (tmp_path / "absent").exists()


@pytest.mark.parametrize("names", [["0002_late.sql"], ["0001_a.sql", "0001_b.sql"], ["one.sql"]])
def test_bad_file_sets_are_rejected(tmp_path: Path, names: list[str]) -> None:
    for name in names:
        (tmp_path / name).write_text(FIRST)
    with pytest.raises(MigrationError):
        discover_migrations(tmp_path)


def test_split_handles_semicolons_inside_strings_comments_and_triggers() -> None:
    statements = split_statements(
        "-- note; here\n"
        "CREATE TABLE a (b TEXT DEFAULT ';'); CREATE TABLE c (d TEXT);\n"
        "CREATE TRIGGER t BEFORE DELETE ON a BEGIN SELECT RAISE(ABORT, 'no;'); END;\n"
        "-- trailing comment\n"
    )
    assert len(statements) == 3


@pytest.mark.parametrize(
    "sql", ["CREATE TABLE a (b TEXT)", "BEGIN; SELECT 1;", "-- x\nCOMMIT;", "/* x */ rollback;"]
)
def test_incomplete_or_transaction_statements_are_rejected(sql: str) -> None:
    with pytest.raises(MigrationError):
        split_statements(sql)


def test_apply_requires_a_transaction(database: Database) -> None:
    connection = database._connect()
    try:
        with pytest.raises(MigrationError, match="transaction"):
            apply_migrations(connection, discover_migrations())
    finally:
        connection.close()
