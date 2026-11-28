"""Take a bounded SQLite backup without creating or recovering live sidecars."""

import sqlite3
from contextlib import closing
from pathlib import Path
from time import monotonic

_SNAPSHOT_SECONDS = 30


class SnapshotError(Exception):
    """SQLite could not take a stable read-only snapshot."""


def backup_readonly(path: Path, target: sqlite3.Connection) -> None:
    wal = path.with_name(path.name + "-wal")
    shm = path.with_name(path.name + "-shm")
    sidecars = (wal.exists(), shm.exists())
    if sidecars[0] != sidecars[1]:
        raise SnapshotError(
            "The store has incomplete SQLite sidecars. Close other Chamberlain processes and "
            "open the store with its installed version to recover it before taking a snapshot."
        )
    # A read-only SQLite open can create WAL sidecars even for a closed store. Without them,
    # read a stable immutable image and reject a concurrent writer.
    quiet = not sidecars[0]
    before = path.stat()
    deadline = monotonic() + _SNAPSHOT_SECONDS

    def progress(status: int, _left: int, _total: int) -> None:
        if status != sqlite3.SQLITE_DONE and monotonic() >= deadline:
            raise SnapshotError(
                "The SQLite snapshot timed out. Try again after other writes finish."
            )

    uri = path.resolve().as_uri() + "?mode=ro" + ("&immutable=1" if quiet else "")
    with closing(sqlite3.connect(uri, uri=True)) as source:
        source.backup(target, pages=256, progress=progress)
    if quiet:
        after = path.stat()
        if (
            (before.st_ino, before.st_size, before.st_mtime_ns)
            != (after.st_ino, after.st_size, after.st_mtime_ns)
            or wal.exists()
            or shm.exists()
        ):
            raise SnapshotError("The store changed during the snapshot. Try again.")
