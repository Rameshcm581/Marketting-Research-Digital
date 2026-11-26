"""Copy a database's files so they can be examined without opening the original."""

import shutil
from pathlib import Path

from publishing_research.errors import DatabaseError

# The write-ahead log or rollback journal can hold changes not yet in the main file.
# The "-shm" index is left out: SQLite rebuilds it.
_COMPANIONS = ("", "-wal", "-journal")


def _state(source: Path) -> list[tuple[int, int] | None]:
    states: list[tuple[int, int] | None] = []
    for suffix in _COMPANIONS:
        path = Path(f"{source}{suffix}")
        if path.is_file():
            status = path.stat()
            states.append((status.st_size, status.st_mtime_ns))
        else:
            states.append(None)
    return states


def copy_database(source: Path, folder: Path) -> Path:
    """Copy the database into `folder` using plain file reads. SQLite never opens `source`."""
    if not source.is_file():
        raise DatabaseError(f"Database {source} does not exist. Nothing was created.")
    target = folder / "audit-copy.db"
    try:
        before = _state(source)
        for suffix, state in zip(_COMPANIONS, before, strict=True):
            if state is not None:
                shutil.copyfile(f"{source}{suffix}", f"{target}{suffix}")
        changed = _state(source) != before
    except OSError as exc:
        raise DatabaseError(f"Cannot copy database {source}: {exc}") from exc
    if changed:
        raise DatabaseError(
            f"Database {source} changed while it was being copied. Stop other commands and "
            "run the audit again."
        )
    return target
