"""Upgrading to migrations 0005 and 0006: safety, failure and recovery."""

import hashlib
import os
import shutil
import signal
import sqlite3
import subprocess
import sys
import threading
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from publishing_research.db import database as database_module
from publishing_research.db.database import Database
from publishing_research.db.migrator import MIGRATIONS_DIR, discover_migrations, split_statements
from publishing_research.domain.llm_requests import DeletionSelection, ReasonGiven, expiry_for
from publishing_research.errors import DatabaseError, InputError, MigrationError
from publishing_research.services.llm_requests import RequestService
from publishing_research.services.projects import ProjectService
from publishing_research.services.samples import load_samples
from tests.conftest import SAMPLE_FILE
from tests.helpers import dump, make_project
from tests.test_database_guards import raw_insert
from tests.test_sample_policy import schema

ROOT = Path(__file__).parent.parent
FILES = sorted(path.name for path in MIGRATIONS_DIR.glob("*.sql"))
HEAD = len(FILES)
COMMITTED = 4  # the newest migration in the last commit
NEW_STATEMENTS = sum(
    len(split_statements(m.sql)) for m in discover_migrations() if m.version > COMMITTED
)


def scripts(folder: Path, up_to: int) -> Path:
    folder.mkdir()
    for name in FILES[:up_to]:
        shutil.copy(MIGRATIONS_DIR / name, folder)
    return folder


def earlier_database(tmp_path: Path, version: int) -> tuple[Database, Database]:
    """(the database as code with `version` migrations sees it, as this code sees it)."""
    old = Database(tmp_path / "research.db", scripts(tmp_path / "scripts", version))
    old.migrate()
    if version >= 2:
        load_samples(old, SAMPLE_FILE)
    make_project(old, name="Real")
    return old, Database(old.path)


def unchanged_rows(before: dict[str, list[object]], after: dict[str, list[object]]) -> None:
    for table, rows in before.items():
        if table not in ("schema_migrations", "sqlite_sequence"):
            assert after[table] == rows, table


def healthy(database: Database) -> None:
    with database.transaction() as connection:
        assert connection.execute("PRAGMA foreign_key_check").fetchall() == []
        assert connection.execute("PRAGMA integrity_check").fetchone()[0] == "ok"


@pytest.mark.parametrize("version", range(1, HEAD))
def test_every_earlier_version_upgrades_without_changing_a_row(
    tmp_path: Path, version: int
) -> None:
    old, new = earlier_database(tmp_path, version)
    before = dump(old)
    with pytest.raises(DatabaseError, match="not up to date"):
        new.check_ready()
    assert new.migrate() == list(range(version + 1, HEAD + 1))
    assert new.migrate() == []
    new.check_ready()
    unchanged_rows(before, dump(new))
    healthy(new)
    with pytest.raises(MigrationError, match="newer"):
        old.check_ready()
    with pytest.raises(MigrationError, match="newer"):
        old.migrate()


def test_0006_only_adds(tmp_path: Path) -> None:
    old, _ = earlier_database(tmp_path, 5)
    before = schema(old)
    # Only up to 0006, so that this shows what 0006 itself does.
    new = Database(old.path, scripts(tmp_path / "up-to-0006", 6))
    assert new.migrate() == [6]
    after = schema(new)
    assert {key: after[key] for key in before} == before
    added = set(after) - set(before)
    assert {name for kind, name in added if kind == "table"} == {"llm_source_revocations"}
    assert sum(kind == "trigger" for kind, _ in added) == 5
    assert all(name.startswith("llm_") for _, name in added)


def test_0005_has_not_changed_since_step_3_1() -> None:
    """A database upgraded with it would be refused if the file changed."""
    digest = hashlib.sha256((MIGRATIONS_DIR / "0005_llm_governance.sql").read_bytes())
    assert digest.hexdigest().startswith("a7b8b09bd5529f5d")


# ---------------------------------------------------------------- atomicity


@pytest.mark.parametrize("broken", FILES[COMMITTED:])
def test_a_failing_migration_leaves_nothing_behind(tmp_path: Path, broken: str) -> None:
    old, new = earlier_database(tmp_path, COMMITTED)
    before_schema, before_rows = schema(old), dump(old)
    folder = scripts(tmp_path / "broken", HEAD)
    with (folder / broken).open("a") as script:
        script.write("\nCREATE TABLE research_projects (again TEXT);\n")
    with pytest.raises(MigrationError, match=f"Migration {int(broken[:4])} failed"):
        Database(old.path, folder).migrate()
    assert schema(old) == before_schema  # even migrations before the failing one
    assert dump(old) == before_rows
    old.check_ready()
    assert new.migrate() == list(range(COMMITTED + 1, HEAD + 1))


# Kills its own process during an upgrade, after `stop` migration statements.
KILLED_UPGRADE = """
import os, signal, sys
from pathlib import Path
from publishing_research.db import migrator
from publishing_research.db.database import Database

path, stop = Path(sys.argv[1]), sys.argv[2]
split, done = migrator.split_statements, [0]

def counted(sql):
    for statement in split(sql):
        yield statement          # control returns here once it has run
        done[0] += 1
        if stop != "before-commit" and done[0] == int(stop):
            os.kill(os.getpid(), signal.SIGKILL)

migrator.split_statements = counted
if stop == "before-commit":
    log = migrator.logger.info
    def info(message, *args):
        log(message, *args)
        if args and args[0] == int(sys.argv[3]):
            os.kill(os.getpid(), signal.SIGKILL)
    migrator.logger.info = info
Database(path).migrate()
"""


@pytest.mark.skipif(not hasattr(signal, "SIGKILL"), reason="needs SIGKILL")
@pytest.mark.parametrize(
    "stop", ["1", str(NEW_STATEMENTS // 2), str(NEW_STATEMENTS), "before-commit"]
)
def test_a_killed_upgrade_leaves_the_old_database(tmp_path: Path, stop: str) -> None:
    old, new = earlier_database(tmp_path, COMMITTED)
    before_schema, before_rows = schema(old), dump(old)
    finished = subprocess.run(  # noqa: S603 - a fixed script and test paths
        [sys.executable, "-c", KILLED_UPGRADE, str(old.path), stop, str(HEAD)],
        env={**os.environ, "PYTHONPATH": str(ROOT / "src")},
        capture_output=True,
        check=False,
    )
    assert finished.returncode == -signal.SIGKILL, finished.stderr.decode()
    old.check_ready()
    assert schema(old) == before_schema
    assert dump(old) == before_rows
    healthy(old)
    assert new.migrate() == list(range(COMMITTED + 1, HEAD + 1))
    unchanged_rows(before_rows, dump(new))


def test_a_busy_database_is_not_half_upgraded(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    old, new = earlier_database(tmp_path, COMMITTED)
    before = schema(old)
    monkeypatch.setattr(database_module, "_BUSY_TIMEOUT_SECONDS", 0.2)
    other = sqlite3.connect(old.path, isolation_level=None)
    try:
        other.execute("BEGIN IMMEDIATE")
        with pytest.raises(DatabaseError, match="locked"):
            new.migrate()
    finally:
        other.close()
    assert schema(old) == before


def test_upgrades_run_at_the_same_time_apply_each_migration_once(tmp_path: Path) -> None:
    _, new = earlier_database(tmp_path, COMMITTED)
    applied: list[list[int]] = []
    threads = [threading.Thread(target=lambda: applied.append(new.migrate())) for _ in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert sorted(applied) == [[], [], [], list(range(COMMITTED + 1, HEAD + 1))]


# ---------------------------------------------------------------- backup and restore


def readme_command(marker: str) -> str:
    text = (ROOT / "README.md").read_text(encoding="utf-8")
    return text.split(f"<!-- {marker} -->\n```bash\n")[1].split("\n```")[0]


def shell(command: str, folder: Path) -> subprocess.CompletedProcess[str]:
    # The README's own commands, run as a user would run them.
    environment = {**os.environ, "PATH": f"{Path(sys.executable).parent}:{os.environ['PATH']}"}
    return subprocess.run(  # noqa: S603 - commands taken from this project's README
        ["/bin/sh", "-c", command],
        cwd=folder,
        env=environment,
        capture_output=True,
        text=True,
        check=False,
    )


def names(path: Path) -> list[str]:
    connection = sqlite3.connect(path)
    try:
        query = "SELECT name FROM research_projects ORDER BY id"
        return [row[0] for row in connection.execute(query)]
    finally:
        connection.close()


def crash(path: Path) -> None:
    """A process that commits a change and is killed before closing the database."""
    code = (
        "import os, signal, sqlite3, sys\n"
        "c = sqlite3.connect(sys.argv[1], isolation_level=None)\n"
        "c.execute('PRAGMA journal_mode=WAL')\n"
        "c.execute('CREATE TABLE made_before_the_crash (x)')\n"
        "os.kill(os.getpid(), signal.SIGKILL)\n"
    )
    subprocess.run([sys.executable, "-c", code, str(path)], check=False)  # noqa: S603


@pytest.mark.skipif(not Path("/bin/sh").exists(), reason="needs a POSIX shell")
def test_the_documented_backup_and_restore(tmp_path: Path) -> None:
    home = tmp_path / "work"
    (home / "data").mkdir(parents=True)
    path = home / "data" / "research.db"
    database = Database(path, scripts(tmp_path / "scripts", COMMITTED))
    database.migrate()
    holder = sqlite3.connect(path)  # an open connection keeps changes in the -wal file
    holder.execute("SELECT 1 FROM research_projects").fetchall()
    make_project(database, name="Before the backup")
    assert Path(f"{path}-wal").stat().st_size > 0

    # What the README warns against really does lose the newest change.
    shutil.copy(path, tmp_path / "main-file-only.db")
    assert names(tmp_path / "main-file-only.db") == []

    result = shell(readme_command("backup-command"), home)
    assert (result.returncode, result.stdout.strip()) == (0, "ok"), result.stderr
    backup = home / "backup-before-upgrade.db"
    assert names(backup) == ["Before the backup"]
    kept = backup.read_bytes()
    assert shell(readme_command("backup-command"), home).returncode != 0  # no overwrite
    assert backup.read_bytes() == kept

    holder.close()
    Database(path).migrate()
    make_project(Database(path), name="After the upgrade")
    crash(path)  # leaves a -wal file behind, as after any killed command
    assert Path(f"{path}-wal").stat().st_size > 0

    result = shell(readme_command("restore-command"), home)
    assert result.returncode == 0, result.stderr
    assert not Path(f"{path}-wal").exists()
    assert names(path) == ["Before the backup"]
    database.check_ready()  # the code that made the backup accepts it again
    assert ("table", "made_before_the_crash") not in schema(database)
    assert "After the upgrade" in names(home / "replaced-database" / "research.db")


@pytest.mark.skipif(not hasattr(signal, "SIGKILL"), reason="needs SIGKILL")
def test_why_the_wal_must_be_moved_when_restoring(tmp_path: Path) -> None:
    """A backup copied next to a crashed database's -wal does not restore it."""
    path = tmp_path / "research.db"
    database = Database(path)
    database.migrate()
    shutil.copy(path, tmp_path / "backup.db")
    crash(path)
    shutil.copy(tmp_path / "backup.db", path)
    assert ("table", "made_before_the_crash") in schema(database)


# ---------------------------------------------------------------- 0006 to 0007 with data

OLD_TEXTS = {
    # request: (status of its outcome, exact stored text)
    1: ("succeeded", '{"user_prompt": "first text with ünïcode and \\\\n escapes"}'),
    2: ("failed", '{"user_prompt": "second"}'),
    3: ("interrupted", '{"user_prompt": "third"}'),
    4: (None, '{"user_prompt": "sent or not, nobody knows"}'),
}
CREATED = "2026-01-15T10:30:00.123456+00:00"


def at_0006_with_requests(tmp_path: Path) -> tuple[Database, Database]:
    """A database as step 3.1 left it: text in llm_requests, and no lifecycle."""
    old, new = earlier_database(tmp_path, 6)
    project = ProjectService(old).list_projects()[-1].id
    for number, (status, text) in OLD_TEXTS.items():
        raw_insert(
            old,
            "llm_requests",
            {
                "project_id": project, "plan_id": f"{number:064d}",
                "task": "research_summary", "provider": "fake", "provider_kind": "offline",
                "model": "m", "prompt_id": "p", "prompt_version": 1,
                "prompt_sha256": "a" * 64, "content": text, "content_sha256": "b" * 64,
                "price_entry": "{}", "estimated_input_tokens": 1, "max_output_tokens": 1,
                "estimated_micro_usd": 7, "requested_at": CREATED,
            },
        )  # fmt: skip
        if status is not None:
            raw_insert(
                old,
                "llm_request_outcomes",
                {
                    "request_id": number, "status": status,
                    "error_kind": None if status == "succeeded" else "timeout",
                    "may_have_been_processed": 1, "latency_ms": 5,
                    "finished_at": "2026-01-15T10:31:00+00:00",
                },
            )  # fmt: skip
    return old, new


def table(database: Database, name: str, order: str = "1") -> list[dict[str, Any]]:
    with database.transaction() as connection:
        return [dict(r) for r in connection.execute(f"SELECT * FROM {name} ORDER BY {order}")]


def test_0007_moves_every_request_without_losing_anything(tmp_path: Path) -> None:
    old, new = at_0006_with_requests(tmp_path)
    before = table(old, "llm_requests")
    outcomes = table(old, "llm_request_outcomes")
    others = {k: v for k, v in dump(old).items() if not k.startswith(("llm_", "schema", "sqlite"))}
    assert new.migrate() == [7]
    healthy(new)

    assert table(new, "llm_requests") == [
        {k: v for k, v in row.items() if k != "content"} for row in before
    ]
    assert {r["request_id"]: r["content"] for r in table(new, "llm_request_content")} == {
        number: text for number, (_, text) in OLD_TEXTS.items()
    }
    assert table(new, "llm_request_outcomes") == outcomes
    assert {k: dump(new)[k] for k in others} == others
    statuses = RequestService(new).list_requests()
    assert [s.state.value for s in statuses] == [
        "transmitted", "failed", "failed", "transmitting"
    ]  # fmt: skip
    for status in statuses:
        assert status.created_at == datetime.fromisoformat(CREATED)
        assert abs(status.expires_at - expiry_for(status.created_at)) < timedelta(seconds=1)
        assert status.content_stored
    events = table(new, "llm_request_events", "request_id, id")
    assert [e["state"] for e in events if e["request_id"] == 4] == [
        "approved", "queued", "transmitting"
    ]  # fmt: skip
    assert {e["detail"] for e in events} == {"recorded by migration 0007"}
    assert table(new, "llm_deletion_batches") == []  # nothing is deleted by upgrading


def test_a_request_of_unknown_fate_is_never_reported_as_unsent(tmp_path: Path) -> None:
    _, new = at_0006_with_requests(tmp_path)
    new.migrate()
    service = RequestService(new)
    with pytest.raises(InputError, match="cannot be recalled"):
        service.cancel(4, ReasonGiven(reason="r"))
    closed = service.close_abandoned(4, ReasonGiven(reason="from before the upgrade"))
    assert closed.state.value == "failed"
    assert table(new, "llm_request_outcomes")[-1]["may_have_been_processed"] == 1


def test_old_requests_are_not_deleted_by_the_upgrade_even_if_already_expired(
    tmp_path: Path,
) -> None:
    _, new = at_0006_with_requests(tmp_path)
    new.migrate()
    much_later = RequestService(new, now=lambda: datetime(2027, 1, 1, tzinfo=UTC))
    plan = much_later.plan_deletion(DeletionSelection(expired=True))
    assert [s.request_id for s in plan.eligible] == [1, 2, 3]
    assert len(table(new, "llm_request_content")) == 4


COPY = "INSERT INTO llm_request_content (request_id, content)\nSELECT id, content FROM llm_requests"


@pytest.mark.parametrize(
    ("flaw", "replacement", "message"),
    [
        ("a row left out", COPY + " WHERE id <> 2", "every_row_copied"),
        ("text altered", COPY.replace("SELECT id, content", "SELECT id, '{}'"),
         "every_row_copied"),
        ("one text altered",
         COPY.replace("SELECT id, content",
                      "SELECT id, CASE id WHEN 3 THEN '{}' ELSE content END"),
         "every_row_copied"),
        ("nothing copied", COPY + " WHERE 0", "every_row_copied"),
    ],
)  # fmt: skip
def test_0007_aborts_unless_every_text_was_copied_exactly(
    tmp_path: Path, flaw: str, replacement: str, message: str
) -> None:
    old, new = at_0006_with_requests(tmp_path)
    before = (schema(old), dump(old))
    folder = scripts(tmp_path / "flawed", HEAD)
    script = folder / FILES[6]
    text = script.read_text()
    assert text.count(COPY) == 1, flaw
    script.write_text(text.replace(COPY, replacement))
    with pytest.raises(MigrationError, match=message):
        Database(old.path, folder).migrate()
    assert (schema(old), dump(old)) == before
    old.check_ready()
    assert new.migrate() == [7]


def test_0007_aborts_on_a_request_without_a_usable_date(tmp_path: Path) -> None:
    old, new = earlier_database(tmp_path, 6)
    project = ProjectService(old).list_projects()[-1].id
    raw_insert(
        old,
        "llm_requests",
        {
            "project_id": project, "plan_id": "c" * 64, "task": "research_summary",
            "provider": "fake", "provider_kind": "offline", "model": "m", "prompt_id": "p",
            "prompt_version": 1, "prompt_sha256": "a" * 64, "content": "{}",
            "content_sha256": "b" * 64, "price_entry": "{}", "estimated_input_tokens": 1,
            "max_output_tokens": 1, "estimated_micro_usd": 1, "requested_at": "not a date",
        },
    )  # fmt: skip
    before = (schema(old), dump(old))
    with pytest.raises(MigrationError, match="Migration 7 failed"):
        new.migrate()
    assert (schema(old), dump(old)) == before


STATEMENTS_IN_0007 = split_statements((MIGRATIONS_DIR / FILES[6]).read_text())
DROP_AT = next(i for i, s in enumerate(STATEMENTS_IN_0007, 1) if "DROP COLUMN content" in s)


@pytest.mark.skipif(not hasattr(signal, "SIGKILL"), reason="needs SIGKILL")
@pytest.mark.parametrize(
    "stop", [str(DROP_AT - 1), str(DROP_AT), str(len(STATEMENTS_IN_0007)), "before-commit"]
)
def test_killing_the_upgrade_around_the_column_drop_keeps_the_text(
    tmp_path: Path, stop: str
) -> None:
    old, new = at_0006_with_requests(tmp_path)
    before = (schema(old), dump(old))
    finished = subprocess.run(  # noqa: S603 - a fixed script and test paths
        [sys.executable, "-c", KILLED_UPGRADE, str(old.path), stop, "7"],
        env={**os.environ, "PYTHONPATH": str(ROOT / "src")},
        capture_output=True,
        check=False,
    )
    assert finished.returncode == -signal.SIGKILL, finished.stderr.decode()
    assert (schema(old), dump(old)) == before
    healthy(old)
    assert new.migrate() == [7]
    assert len(table(new, "llm_request_content")) == 4


@pytest.mark.skipif(not Path("/bin/sh").exists(), reason="needs a POSIX shell")
def test_restoring_a_0006_backup_after_upgrading_with_the_documented_commands(
    tmp_path: Path,
) -> None:
    home = tmp_path / "work"
    (home / "data").mkdir(parents=True)
    old, _ = at_0006_with_requests(tmp_path)
    path = home / "data" / "research.db"
    source, target = sqlite3.connect(old.path), sqlite3.connect(path)
    source.backup(target)
    source.close()
    target.close()
    as_0006 = Database(path, tmp_path / "scripts")
    before = dump(as_0006)

    result = shell(readme_command("backup-command"), home)
    assert (result.returncode, result.stdout.strip()) == (0, "ok"), result.stderr
    Database(path).migrate()
    RequestService(Database(path)).delete_content(
        DeletionSelection(request_ids=(1,)), ReasonGiven(reason="r")
    )
    result = shell(readme_command("restore-command"), home)
    assert result.returncode == 0, result.stderr
    as_0006.check_ready()
    assert dump(as_0006) == before  # the deleted text is back, as the README warns
