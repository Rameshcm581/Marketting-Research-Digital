"""Step 3.1.1: keeping request text for 90 days and deleting it on command."""

import json
import os
import shutil
import signal
import sqlite3
import subprocess
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from publishing_research.db.database import Database
from publishing_research.db.migrator import MIGRATIONS_DIR
from publishing_research.db.repositories.llm_requests import LlmRequestRepository
from publishing_research.domain.llm import RevocationCreate
from publishing_research.domain.llm_requests import (
    RETENTION_DAYS,
    RETENTION_REASON,
    DeletionSelection,
    ReasonGiven,
)
from publishing_research.errors import (
    ApprovalError,
    DatabaseError,
    InputError,
    NotFoundError,
)
from publishing_research.services.llm_requests import RequestService
from tests.helpers import dump, make_project
from tests.llm_support import ALLOWED, World, approve
from tests.test_cli_and_config import CREATE, run
from tests.test_database_guards import raw_insert
from tests.test_llm_permissions import (
    import_keywords,
    imported_without_measurements,
    keyword_spec,
    measured_keyword,
    request_row,
    without_earlier_safeguards,
)

ROOT = Path(__file__).parent.parent
WHY = ReasonGiven(reason="a licence ended")
QUESTION = "QUESTION-MARKER-5c1e9 is only ever in the request"
EXCERPT = "EXCERPT-MARKER-77aa2 is also in the evidence table"
LONG = " filler to spread the request over several database pages." * 60
CONTENT_TABLES = (
    "sources", "evidence", "keywords", "keyword_metrics", "research_projects",
    "project_seed_keywords", "retractions",
)  # fmt: skip
METADATA_TABLES = (
    "llm_requests", "llm_request_evidence", "llm_request_keywords", "llm_request_outcomes",
    "llm_request_events", "llm_request_retention", "llm_evidence_grants",
)  # fmt: skip


@pytest.fixture
def world(database: Database) -> World:
    return World(database, make_project(database).id)


def sent(world: World, *, question: str = QUESTION, **source: Any) -> int:
    """One finished request whose text holds both markers."""
    item = world.evidence(world.source(**source).id, excerpt=EXCERPT + LONG)
    world.grant(item.id)
    gateway = world.gateway()
    spec = world.spec(item.id, question=question)
    return gateway.execute(spec, approve(gateway.preview(spec))).request_id


def future(days: float = RETENTION_DAYS + 1) -> Any:
    return lambda: datetime.now(UTC) + timedelta(days=days)


def chosen(**values: Any) -> DeletionSelection:
    return DeletionSelection(**values)


def in_files(database: Database, marker: str) -> dict[str, bool]:
    """Which of the database's files hold these bytes."""
    found = {}
    for suffix in ("", "-wal", "-journal", "-shm"):
        path = Path(f"{database.path}{suffix}")
        if path.is_file():
            found[suffix or "database"] = marker.encode() in path.read_bytes()
    return found


def anywhere_in_records(database: Database, marker: str) -> set[str]:
    return {table for table, rows in dump(database).items() if marker in str(rows)}


# ---------------------------------------------------------------- nothing automatic


def test_nothing_is_deleted_until_a_command_asks(world: World) -> None:
    sent(world)
    long_after = RequestService(world.database, now=future(400))
    before = dump(world.database)
    long_after.list_requests()
    long_after.plan_deletion(chosen(expired=True))
    gateway = world.gateway()
    item = world.permitted()
    gateway.preview(world.spec(item.id))
    for table in ("llm_request_content", "llm_requests", "llm_content_deletions"):
        assert dump(world.database)[table] == before[table]


# ---------------------------------------------------------------- the dry run


@pytest.mark.parametrize("how", ["expired", "request", "project", "source"])
def test_a_dry_run_says_what_would_happen_and_changes_nothing(world: World, how: str) -> None:
    request = sent(world)
    source = world.records.list_sources(world.project_id)[0].id
    selection = {
        "expired": chosen(expired=True),
        "request": chosen(request_ids=(request,)),
        "project": chosen(project_id=world.project_id),
        "source": chosen(source_id=source),
    }[how]
    before = dump(world.database)
    files_before = world.database.path.read_bytes()
    plan = RequestService(world.database, now=future()).plan_deletion(selection)
    assert [s.request_id for s in plan.eligible] == [request]
    assert plan.skipped == ()
    assert dump(world.database) == before
    assert world.database.path.read_bytes() == files_before
    assert "MARKER" not in plan.model_dump_json()  # it never reads the text


# ---------------------------------------------------------------- expiry


@pytest.mark.parametrize(
    ("age", "expired"),
    [
        (timedelta(days=RETENTION_DAYS) - timedelta(minutes=1), False),
        (timedelta(days=RETENTION_DAYS) + timedelta(seconds=1), True),
    ],
)
def test_expiry_is_ninety_days_after_creation(world: World, age: timedelta, expired: bool) -> None:
    request = sent(world)
    created = RequestService(world.database).get(request).created_at
    service = RequestService(world.database, now=lambda: created + age)
    result = service.delete_content(chosen(expired=True))
    assert result.deleted == ((request,) if expired else ())
    assert service.get(request).content_stored is not expired


def test_expired_deletion_leaves_newer_requests_alone(world: World) -> None:
    old = sent(world)
    created = RequestService(world.database).get(old).created_at
    new = sent(world, question="a second one")
    # Just after the first expires; the second was created later.
    newer = RequestService(world.database).get(new).created_at
    moment = created + timedelta(days=RETENTION_DAYS) + (newer - created) / 2
    result = RequestService(world.database, now=lambda: moment).delete_content(chosen(expired=True))
    assert result.deleted == (old,)
    assert RequestService(world.database).get(new).content_stored


def test_expired_deletion_records_its_cause(world: World) -> None:
    sent(world)
    service = RequestService(world.database, now=future())
    result = service.delete_content(chosen(expired=True))
    [batch] = world.rows("llm_deletion_batches")
    assert (batch["id"], batch["cause"], batch["reason"]) == (
        result.batch_id,
        "retention",
        RETENTION_REASON,
    )
    assert json.loads(batch["selection"])["expired"] is True
    [deletion] = world.rows("llm_content_deletions")
    assert deletion["deleted_at"] == batch["requested_at"]
    [cleanup] = world.rows("llm_deletion_cleanups")
    assert cleanup["batch_id"] == result.batch_id


def test_nothing_to_delete_writes_nothing(world: World) -> None:
    sent(world)
    before = dump(world.database)
    result = RequestService(world.database).delete_content(chosen(expired=True))
    assert (result.deleted, result.batch_id, result.cleanup_complete) == ((), None, True)
    assert dump(world.database) == before


# ---------------------------------------------------------------- explicit deletion


def test_explicit_deletion_needs_a_reason(world: World) -> None:
    request = sent(world)
    with pytest.raises(InputError, match="needs a reason"):
        RequestService(world.database).delete_content(chosen(request_ids=(request,)))
    assert RequestService(world.database).get(request).content_stored


def test_explicit_deletion_keeps_everything_but_the_text(world: World) -> None:
    request = sent(world)
    keyword_request = measured_keyword(world, world.source(source_type="data_provider").id)
    assert keyword_request
    before = dump(world.database)
    result = RequestService(world.database).delete_content(chosen(request_ids=(request,)), WHY)
    assert result.deleted == (request,)
    after = dump(world.database)
    for table in (*CONTENT_TABLES, *METADATA_TABLES):
        assert after[table] == before[table], table
    assert after["llm_request_content"] == []
    [batch] = world.rows("llm_deletion_batches")
    assert (batch["cause"], batch["reason"]) == ("explicit", WHY.reason)


def test_deleted_text_is_gone_from_the_records_and_the_files(world: World) -> None:
    request = sent(world)
    assert anywhere_in_records(world.database, QUESTION) == {"llm_request_content"}
    assert any(in_files(world.database, QUESTION).values())
    result = RequestService(world.database).delete_content(chosen(request_ids=(request,)), WHY)
    assert result.cleanup_complete
    assert anywhere_in_records(world.database, QUESTION) == set()
    assert not any(in_files(world.database, QUESTION).values())
    # The original evidence is a different record and is never touched.
    assert anywhere_in_records(world.database, EXCERPT) == {"evidence"}
    assert any(in_files(world.database, EXCERPT).values())


def test_a_status_after_deletion(world: World) -> None:
    request = sent(world)
    service = RequestService(world.database)
    service.delete_content(chosen(request_ids=(request,)), WHY)
    status = service.get(request)
    assert not status.content_stored
    assert status.content_deleted_at is not None
    assert not status.cleanup_pending
    assert status.expires_at - status.created_at == timedelta(days=RETENTION_DAYS)
    assert status.state.value == "transmitted"


def test_approval_numbering_survives_deletion(world: World) -> None:
    item = world.permitted()
    gateway = world.gateway()
    spec = world.spec(item.id)
    old = approve(gateway.preview(spec))
    gateway.execute(spec, old)
    RequestService(world.database).delete_content(chosen(request_ids=(1,)), WHY)
    assert gateway.preview(spec).attempt == 2
    with pytest.raises(ApprovalError, match="already used"):
        gateway.execute(spec, old)


def test_deleting_by_project_leaves_other_projects(world: World) -> None:
    mine = sent(world)
    other = World(world.database, make_project(world.database, name="Other").id)
    theirs = sent(other, question="theirs")
    result = RequestService(world.database).delete_content(chosen(project_id=world.project_id), WHY)
    assert result.deleted == (mine,)
    assert RequestService(world.database).get(theirs).content_stored


@pytest.mark.parametrize(
    "through",
    ["evidence", "imported keyword", "import without measurements", "measured keyword"],
)
def test_deleting_by_source_finds_every_use_of_it(
    world: World, tmp_path: Path, through: str
) -> None:
    unrelated = sent(world, question="unrelated")
    gateway = world.gateway()
    if through == "evidence":
        item = world.permitted()
        source, spec = item.source_id, world.spec(item.id)
    elif through == "imported keyword":
        [keyword] = import_keywords(world, tmp_path, **ALLOWED)
        source = world.records.list_sources(world.project_id)[-1].id
        spec = keyword_spec(world, keyword)
    elif through == "import without measurements":
        source = world.source(source_type="data_provider").id
        keyword, _ = imported_without_measurements(world, source)
        spec = keyword_spec(world, keyword)
    else:
        source = world.source(source_type="data_provider").id
        spec = keyword_spec(world, measured_keyword(world, source))
    request = gateway.execute(spec, approve(gateway.preview(spec))).request_id
    result = RequestService(world.database).delete_content(chosen(source_id=source), WHY)
    assert result.deleted == (request,)
    assert RequestService(world.database).get(unrelated).content_stored


def test_the_source_itself_is_never_deleted_or_retracted(world: World) -> None:
    sent(world)
    [source] = world.records.list_sources(world.project_id)
    RequestService(world.database).delete_content(chosen(source_id=source.id), WHY)
    [record] = world.records.list_source_records(world.project_id)
    assert record.source == source
    assert record.is_active
    assert len(world.records.list_evidence(world.project_id)) == 1


def test_revoking_or_retracting_deletes_no_text(world: World) -> None:
    sent(world)
    [source] = world.records.list_sources(world.project_id)
    world.permissions.revoke_source(source.id, RevocationCreate(reason="r"))
    assert world.count("llm_request_content") == 1


@pytest.mark.parametrize("stage", ["approved", "queued", "transmitting"])
def test_unfinished_requests_are_skipped(world: World, stage: str) -> None:
    finished = sent(world)
    item = world.permitted()
    gateway = world.gateway()
    handle = gateway.approve(world.spec(item.id), approve(gateway.preview(world.spec(item.id))))
    if stage != "approved":
        gateway.queue(handle)
    if stage == "transmitting":
        raw_insert(
            world.database,
            "llm_request_events",
            {
                "request_id": handle.request_id,
                "state": "transmitting",
                "recorded_at": (datetime.now(UTC).isoformat()),
            },
        )
    service = RequestService(world.database, now=future())
    result = service.delete_content(chosen(expired=True))
    assert result.deleted == (finished,)
    [(skipped, why)] = result.skipped
    assert skipped == handle.request_id
    assert why == f"it is {stage}, not finished: cancel or close it first"
    assert service.get(handle.request_id).content_stored


@pytest.mark.parametrize("ending", ["cancelled", "failed"])
def test_cancelled_and_failed_requests_can_be_deleted(world: World, ending: str) -> None:
    item = world.permitted()
    if ending == "failed":
        from publishing_research.llm.providers.fake import FakeBehaviour

        world.fakes.behaviour = FakeBehaviour.TIMEOUT
    gateway = world.gateway()
    spec = world.spec(item.id)
    handle = gateway.approve(spec, approve(gateway.preview(spec)))
    if ending == "cancelled":
        gateway.cancel(handle, WHY)
    else:
        from publishing_research.errors import ProviderCallError

        gateway.queue(handle)
        with pytest.raises(ProviderCallError):
            gateway.transmit(handle)
    result = RequestService(world.database).delete_content(
        chosen(request_ids=(handle.request_id,)), WHY
    )
    assert result.deleted == (handle.request_id,)


def test_deleting_twice_is_reported_not_repeated(world: World) -> None:
    request = sent(world)
    service = RequestService(world.database)
    service.delete_content(chosen(request_ids=(request,)), WHY)
    again = service.delete_content(chosen(request_ids=(request, request)), WHY)
    assert again.deleted == ()
    assert again.skipped == ((request, "its text has already been deleted"),)
    assert world.count("llm_deletion_batches") == 1


@pytest.mark.parametrize(
    "values",
    [{"request_ids": (99,)}, {"project_id": 99}, {"source_id": 99}],
)
def test_naming_something_that_does_not_exist_deletes_nothing(
    world: World, values: dict[str, Any]
) -> None:
    sent(world)
    with pytest.raises(NotFoundError):
        RequestService(world.database).delete_content(chosen(**values), WHY)
    assert world.count("llm_request_content") == 1


def test_one_unknown_id_stops_the_whole_deletion(world: World) -> None:
    request = sent(world)
    with pytest.raises(NotFoundError):
        RequestService(world.database).delete_content(chosen(request_ids=(request, 99)), WHY)
    assert world.count("llm_request_content") == 1


@pytest.mark.parametrize(
    "values",
    [{}, {"expired": True, "project_id": 1}, {"request_ids": (1,), "source_id": 1},
     {"request_ids": (0,)}],
)  # fmt: skip
def test_exactly_one_way_of_choosing(values: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        DeletionSelection.model_validate(values)


# ---------------------------------------------------------------- interruption


def test_a_failure_during_deletion_deletes_nothing(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    first, second = sent(world), sent(world, question="second")
    original = LlmRequestRepository.delete_content

    def fail_on_the_second(self: Any, request_id: int, *rest: Any) -> None:
        if request_id == second:
            raise DatabaseError("stopped part way")
        original(self, request_id, *rest)

    monkeypatch.setattr(LlmRequestRepository, "delete_content", fail_on_the_second)
    before = dump(world.database)
    with pytest.raises(DatabaseError, match="part way"):
        RequestService(world.database).delete_content(chosen(request_ids=(first, second)), WHY)
    assert dump(world.database) == before


KILLED_DELETION = """
import os, signal, sys
from pathlib import Path
from publishing_research.db.database import Database
from publishing_research.db.repositories.llm_requests import LlmRequestRepository
from publishing_research.domain.llm_requests import DeletionSelection, ReasonGiven
from publishing_research.services.llm_requests import RequestService

path, where = Path(sys.argv[1]), sys.argv[2]
die = lambda: os.kill(os.getpid(), signal.SIGKILL)
if where == "during the transaction":
    original = LlmRequestRepository.delete_content
    def delete(self, *args):
        original(self, *args)
        die()
    LlmRequestRepository.delete_content = delete
elif where == "before cleaning":
    Database.compact = lambda self: die()
else:
    compact = Database.compact
    def then_die(self):
        compact(self)
        die()
    Database.compact = then_die
RequestService(Database(path)).delete_content(
    DeletionSelection(request_ids=(1, 2)), ReasonGiven(reason="r"))
"""


@pytest.mark.skipif(not hasattr(signal, "SIGKILL"), reason="needs SIGKILL")
@pytest.mark.parametrize(
    "where", ["during the transaction", "before cleaning", "before recording the cleanup"]
)
def test_a_killed_deletion_can_always_be_completed(world: World, where: str) -> None:
    sent(world)
    sent(world, question="the other " + QUESTION)
    finished = subprocess.run(  # noqa: S603 - a fixed script and test paths
        [sys.executable, "-c", KILLED_DELETION, str(world.database.path), where],
        env={**os.environ, "PYTHONPATH": str(ROOT / "src")},
        capture_output=True,
        check=False,
    )
    assert finished.returncode == -signal.SIGKILL, finished.stderr.decode()
    service = RequestService(world.database)
    statuses = service.list_requests()
    if where == "during the transaction":
        # All or nothing: nothing.
        assert [s.content_stored for s in statuses] == [True, True]
        assert world.count("llm_deletion_batches") == 0
        service.delete_content(chosen(request_ids=(1, 2)), WHY)
    else:
        # Deleted from the records, and known to be unfinished.
        assert [s.content_stored for s in statuses] == [False, False]
        assert [s.cleanup_pending for s in statuses] == [True, True]
        assert world.count("llm_deletion_cleanups") == 0
        assert service.complete_cleanups()
    assert [s.cleanup_pending for s in service.list_requests()] == [False, False]
    assert world.count("llm_deletion_cleanups") == 1
    assert not any(in_files(world.database, QUESTION).values())


def test_while_the_database_is_in_use_cleaning_waits_and_says_so(world: World) -> None:
    request = sent(world)
    reader = sqlite3.connect(world.database.path, isolation_level=None)
    reader.execute("BEGIN")
    reader.execute("SELECT count(*) FROM llm_requests").fetchall()  # holds a snapshot
    try:
        service = RequestService(world.database)
        result = service.delete_content(chosen(request_ids=(request,)), WHY)
        assert result.deleted == (request,)
        assert not result.cleanup_complete
        assert service.get(request).cleanup_pending
        assert anywhere_in_records(world.database, QUESTION) == set()
        assert any(in_files(world.database, QUESTION).values())  # why it is reported
    finally:
        reader.close()
    assert service.complete_cleanups()
    assert not service.get(request).cleanup_pending
    assert not any(in_files(world.database, QUESTION).values())


def test_a_locked_database_leaves_cleaning_pending(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("publishing_research.db.database._BUSY_TIMEOUT_SECONDS", 0.2)
    writer = sqlite3.connect(world.database.path, isolation_level=None)
    writer.execute("BEGIN IMMEDIATE")
    try:
        assert not world.database.compact()
    finally:
        writer.close()
    assert world.database.compact()


def test_cleaning_a_file_that_is_not_a_database_is_an_error(tmp_path: Path) -> None:
    path = tmp_path / "not.db"
    path.write_text("not a database " * 100)
    with pytest.raises(DatabaseError):
        Database(path).compact()


def test_cleaning_also_removes_text_left_by_earlier_unprotected_deletions(
    tmp_path: Path,
) -> None:
    """Text freed before secure deletion was on stays in the file until it is rewritten."""
    path = tmp_path / "old.db"
    connection = sqlite3.connect(path, isolation_level=None)
    connection.execute("PRAGMA journal_mode = WAL")
    connection.execute("PRAGMA secure_delete = OFF")
    connection.execute("CREATE TABLE t (v TEXT)")
    connection.execute("INSERT INTO t VALUES (?)", ("x" * 9_000 + QUESTION + "y" * 9_000,))
    connection.execute("DELETE FROM t")
    connection.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    connection.close()
    assert QUESTION.encode() in path.read_bytes()
    assert Database(path).compact()
    assert not any(in_files(Database(path), QUESTION).values())


def test_every_connection_overwrites_what_it_deletes(world: World) -> None:
    with world.database.transaction() as connection:
        assert connection.execute("PRAGMA secure_delete").fetchone()[0] == 1


# ---------------------------------------------------------------- database rules


@pytest.fixture
def stored(world: World) -> World:
    sent(world)
    return world


def refused(world: World, statement: str, message: str) -> None:
    before = dump(world.database)
    with (
        pytest.raises(DatabaseError, match=message),
        world.database.transaction(write=True) as connection,
    ):
        connection.execute(statement)
    assert dump(world.database) == before


@pytest.mark.parametrize(
    ("statement", "message"),
    [
        ("DELETE FROM llm_request_content", "record the deletion before"),
        ("UPDATE llm_request_content SET content = '{}'", "cannot be edited"),
        ("INSERT OR REPLACE INTO llm_request_content VALUES (1, '{}')", "written once"),
        ("UPDATE llm_request_retention SET created_at = created_at", "append-only"),
        ("DELETE FROM llm_request_retention", "append-only"),
        ("UPDATE llm_request_events SET detail = 'x'", "append-only"),
        ("DELETE FROM llm_request_events", "append-only"),
    ],
)
def test_the_database_protects_stored_requests(stored: World, statement: str, message: str) -> None:
    refused(stored, statement, message)


@pytest.mark.parametrize("table", [
    "llm_deletion_batches", "llm_content_deletions", "llm_deletion_cleanups",
])  # fmt: skip
@pytest.mark.parametrize("verb", ["UPDATE {} SET rowid = rowid", "DELETE FROM {}"])
def test_deletion_records_are_append_only(stored: World, table: str, verb: str) -> None:
    RequestService(stored.database).delete_content(chosen(request_ids=(1,)), WHY)
    refused(stored, verb.format(table), "append-only")


def test_deleted_text_cannot_be_put_back(stored: World) -> None:
    RequestService(stored.database).delete_content(chosen(request_ids=(1,)), WHY)
    refused(stored, "INSERT INTO llm_request_content VALUES (1, '{}')", "never put back")


def test_a_deletion_record_alone_keeps_text_out(world: World) -> None:
    """A request with a deletion record but no lifecycle events cannot normally exist.
    Building one shows that this guard does not depend on the lifecycle one."""
    deleted, untouched = request_row(world), request_row(world)
    without_earlier_safeguards(world, "DROP TRIGGER llm_content_deletions_only_when_finished")
    deletion_row(world, deleted, batch_row(world), "t")
    insert = "INSERT INTO llm_request_content VALUES ({}, '{{}}')"
    refused(world, insert.format(deleted), "never put back")
    with world.database.transaction(write=True) as connection:  # the control
        connection.execute(insert.format(untouched))


def batch_row(world: World, cause: str = "explicit", **changes: Any) -> int:
    raw_insert(
        world.database,
        "llm_deletion_batches",
        {"cause": cause, "reason": "r", "selection": "{}", "requested_at": "t", **changes},
    )
    return int(world.rows("llm_deletion_batches")[-1]["id"])


def deletion_row(world: World, request: int, batch: int, at: str) -> None:
    raw_insert(
        world.database,
        "llm_content_deletions",
        {"request_id": request, "batch_id": batch, "deleted_at": at},
    )


@pytest.mark.parametrize("stage", [(), ("approved",), ("approved", "queued"),
                                   ("approved", "queued", "transmitting")])  # fmt: skip
def test_the_database_refuses_to_delete_an_unfinished_request(
    world: World, stage: tuple[str, ...]
) -> None:
    request = request_row(world)
    for step in stage:
        raw_insert(
            world.database,
            "llm_request_events",
            {"request_id": request, "state": step, "recorded_at": "t"},
        )
    with pytest.raises(DatabaseError, match="only the text of a finished request"):
        deletion_row(world, request, batch_row(world), "2030-01-01T00:00:00+00:00")


def test_the_database_refuses_early_deletion_in_the_name_of_retention(stored: World) -> None:
    batch = batch_row(stored, "retention")
    soon = (datetime.now(UTC) + timedelta(days=89)).isoformat()
    with pytest.raises(DatabaseError, match="has not reached the end"):
        deletion_row(stored, 1, batch, soon)
    deletion_row(stored, 1, batch, (datetime.now(UTC) + timedelta(days=91)).isoformat())


@pytest.mark.parametrize("changes", [{"cause": "tidying"}, {"reason": "  "}, {"selection": "no"}])
def test_the_database_checks_a_deletion_batch(world: World, changes: dict[str, str]) -> None:
    with pytest.raises(DatabaseError, match="constraint failed"):
        batch_row(world, **changes)


@pytest.mark.parametrize(
    "expires",
    ["2026-03-31T00:00:00+00:00", "2026-04-02T00:00:00+00:00", "2027-01-01", "never"],
)
def test_the_database_holds_expiry_to_ninety_days(world: World, expires: str) -> None:
    request = request_row(world)
    row = {"request_id": request, "created_at": "2026-01-01T00:00:00+00:00"}
    with pytest.raises(DatabaseError, match="CHECK constraint"):
        raw_insert(world.database, "llm_request_retention", {**row, "expires_at": expires})
    raw_insert(
        world.database,
        "llm_request_retention",
        {**row, "expires_at": "2026-04-01T00:00:00+00:00"},
    )


# ---------------------------------------------------------------- backups


def test_a_backup_made_before_deletion_brings_the_text_back(world: World, tmp_path: Path) -> None:
    request = sent(world)
    backup = tmp_path / "backup.db"
    source, target = sqlite3.connect(world.database.path), sqlite3.connect(backup)
    source.backup(target)
    source.close()
    target.close()
    RequestService(world.database).delete_content(chosen(request_ids=(request,)), WHY)
    assert QUESTION.encode() in backup.read_bytes()  # deletion cannot reach backups

    for suffix in ("-wal", "-shm"):
        Path(f"{world.database.path}{suffix}").unlink(missing_ok=True)
    shutil.copy(backup, world.database.path)
    service = RequestService(world.database)
    assert service.get(request).content_stored  # back again
    assert world.count("llm_deletion_batches") == 0  # and the record of deleting is gone
    service.delete_content(chosen(request_ids=(request,)), WHY)  # so it must be redone
    assert not any(in_files(world.database, QUESTION).values())


# ---------------------------------------------------------------- the command line


def command_line_world(capsys: pytest.CaptureFixture[str]) -> World:
    run(capsys, "init-db")
    run(capsys, *CREATE)
    return World(Database(Path("data/research.db")), 1)


def test_listing_shows_states_and_dates_and_never_text(
    capsys: pytest.CaptureFixture[str],
) -> None:
    world = command_line_world(capsys)
    sent(world)
    code, out, _ = run(capsys, "llm-requests", "list")
    assert code == 0
    assert "Requests: 1" in out
    assert "[R1] project 1 research_summary fake/fake-model-1  transmitted" in out
    assert "text: stored" in out
    assert "MARKER" not in out
    assert "Requests: 1" in run(capsys, "llm-requests", "list", "--project", "1")[1]


def test_the_dry_run_and_deletion_commands(capsys: pytest.CaptureFixture[str]) -> None:
    world = command_line_world(capsys)
    sent(world)
    command = ("llm-requests", "delete-content", "--request", "1")
    before = dump(world.database)
    code, out, _ = run(capsys, *command, "--dry-run")
    assert code == 0
    assert "Dry run: nothing was changed. Text that would be deleted: 1" in out
    assert dump(world.database) == before

    code, _, err = run(capsys, *command)
    assert code == 1
    assert "needs a reason" in err
    code, out, _ = run(capsys, *command, "--reason", "no longer needed")
    assert code == 0
    assert "Deleted the stored text of 1 request(s) (deletion batch 1): R1" in out
    assert "Backups made earlier still hold the text." in out
    assert "text: deleted " in run(capsys, "llm-requests", "list")[1]
    code, out, _ = run(capsys, *command, "--reason", "again", "--dry-run")
    assert "Would keep R1: its text has already been deleted" in out
    code, out, _ = run(capsys, *command, "--reason", "again")
    assert "Deleted the stored text of 0 request(s)" in out
    assert "Kept R1" in out


def test_the_expired_command_finds_nothing_new_enough(
    capsys: pytest.CaptureFixture[str],
) -> None:
    sent(command_line_world(capsys))
    code, out, _ = run(capsys, "llm-requests", "delete-content", "--expired")
    assert code == 0
    assert "Deleted the stored text of 0 request(s)" in out


def test_an_incomplete_cleanup_fails_the_command(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    sent(command_line_world(capsys))
    with monkeypatch.context() as busy:
        busy.setattr(Database, "compact", lambda _self: False)
        code, out, err = run(
            capsys, "llm-requests", "delete-content", "--project", "1", "--reason", "r"
        )
        assert code == 1
        assert "Deleted the stored text of 1 request(s)" in out
        assert "have NOT been cleaned" in err
        assert "file cleanup pending" in run(capsys, "llm-requests", "list")[1]
        assert run(capsys, "llm-requests", "cleanup")[0] == 1
    code, out, _ = run(capsys, "llm-requests", "cleanup")
    assert (code, out.strip()) == (0, "No file cleanup is pending.")
    assert "pending" not in run(capsys, "llm-requests", "list")[1]


def test_the_cancel_and_close_commands(capsys: pytest.CaptureFixture[str]) -> None:
    world = command_line_world(capsys)
    item = world.permitted()
    gateway = world.gateway()
    spec = world.spec(item.id)
    gateway.approve(spec, approve(gateway.preview(spec)))
    code, _, err = run(capsys, "llm-requests", "close", "1", "--reason", "r")
    assert code == 1
    assert "only a request left transmitting" in err
    code, out, _ = run(capsys, "llm-requests", "cancel", "1", "--reason", "r")
    assert (code, "Nothing of it was sent." in out) == (0, True)
    code, _, err = run(capsys, "llm-requests", "cancel", "1", "--reason", "r")
    assert code == 1
    assert "cannot be recalled" in err


def test_the_close_command_warns_that_the_request_may_have_been_sent(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    world = command_line_world(capsys)
    item = world.permitted()
    gateway = world.gateway()
    spec = world.spec(item.id)
    handle = gateway.approve(spec, approve(gateway.preview(spec)))
    gateway.queue(handle)
    raw_insert(
        world.database,
        "llm_request_events",
        {"request_id": 1, "state": "transmitting",
         "recorded_at": "2026-01-01T00:00:00+00:00"},
    )  # fmt: skip
    code, out, _ = run(capsys, "llm-requests", "close", "1", "--reason", "crashed")
    assert code == 0
    assert "MAY HAVE BEEN SENT and cannot be recalled" in out


@pytest.mark.parametrize(
    "extra", [[], ["--expired", "--project", "1"], ["--request", "1", "--source", "1"]]
)
def test_the_command_needs_exactly_one_selection(
    capsys: pytest.CaptureFixture[str], extra: list[str]
) -> None:
    with pytest.raises(SystemExit) as stopped:
        run(capsys, "llm-requests", "delete-content", *extra)
    assert stopped.value.code == 2


# ---------------------------------------------------------------- never automatically


OLDER_COMMANDS = [
    ("llm-requests", "list"),
    ("llm-requests", "cleanup"),
    ("llm-requests", "delete-content", "--expired"),
    ("llm-requests", "delete-content", "--expired", "--dry-run"),
    ("llm-requests", "cancel", "1", "--reason", "r"),
    ("llm-requests", "close", "1", "--reason", "r"),
    ("project", "list"),
    ("source", "list", "1"),
    ("keywords", "list", "1"),
    ("samples", "load"),
]


@pytest.mark.parametrize("version", [4, 6])
@pytest.mark.parametrize("command", OLDER_COMMANDS)
def test_no_command_upgrades_a_database_except_init_db(
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
    version: int,
    command: tuple[str, ...],
) -> None:
    folder = tmp_path / "older-scripts"
    folder.mkdir()
    for path in sorted(MIGRATIONS_DIR.glob("*.sql"))[:version]:
        shutil.copy(path, folder)
    target = tmp_path / "older.db"
    older = Database(target, folder)
    older.migrate()
    make_project(older)

    def schema() -> list[tuple[Any, ...]]:
        with older.transaction() as connection:
            query = "SELECT type, name, sql FROM sqlite_master ORDER BY name"
            return [tuple(row) for row in connection.execute(query)]

    before = (schema(), dump(older))
    code, _, err = run(capsys, "--db", str(target), *command)
    assert code == 1
    assert "is not up to date" in err
    assert (schema(), dump(older)) == before
    older.check_ready()
