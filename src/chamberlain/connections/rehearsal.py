"""Create and remove isolated data-root snapshots (S-21)."""

import importlib
import os
import shutil
import sqlite3
import stat
import sys
from collections.abc import Generator
from contextlib import closing, contextmanager, suppress
from pathlib import Path
from typing import Any
from uuid import uuid4

from chamberlain.connections.load import CONFIG_DIR
from chamberlain.connections.rehearsal_expiry import cancel_expiry, schedule_expiry
from chamberlain.connectors.thunderbird.native_host import private_directory
from chamberlain.dataroot import (
    PENDING_REHEARSAL_MARKER,
    REHEARSAL_MARKER,
    REHEARSAL_SUFFIX,
    RehearsalInfo,
    absolute_path,
    check_plain_path,
    is_link,
    read_rehearsal_marker,
    refuse_inside_checkout,
    rehearsal_path,
)
from chamberlain.memory.artifacts import ARTIFACTS_DIR
from chamberlain.ports.clock import Clock, SystemClock
from chamberlain.schema.errors import ChamberlainError, ErrorCode
from chamberlain.store.db import DB_NAME
from chamberlain.store.snapshot import SnapshotError, backup_readonly

_LOCK: Any = importlib.import_module("msvcrt" if os.name == "nt" else "fcntl")


def copy_path(root: Path) -> Path:
    return rehearsal_path(absolute_path(root))


def start(root: Path, *, clock: Clock | None = None) -> Path:
    """Copy the live root and publish the marker only once the snapshot is ready."""
    root = absolute_path(refuse_inside_checkout(root))
    if root.name and not root.name.casefold().endswith(REHEARSAL_SUFFIX):
        reap_expired(root, clock=clock)
    try:
        if (
            not root.name
            or root.name.casefold().endswith(REHEARSAL_SUFFIX)
            or root.resolve(strict=True) != root
            or read_rehearsal_marker(root) is not None
        ):
            raise _error("Start a rehearsal from the live data directory.")
        check_plain_path(root, directory=True)
        target = refuse_inside_checkout(copy_path(root))
        database = root / DB_NAME
        check_plain_path(database, directory=False)
        for suffix in ("-wal", "-shm", "-journal"):
            with suppress(FileNotFoundError):
                check_plain_path(database.with_name(database.name + suffix), directory=False)
        with _lifecycle_lock(target):
            try:
                target.mkdir(mode=0o700)
            except FileExistsError as error:
                raise _error("A rehearsal already occupies this path. Reset it first.") from error
            scheduled: RehearsalInfo | None = None
            try:
                private_directory(target)
                info = RehearsalInfo(root, (clock or SystemClock()).now(), uuid4().hex)
                pending = target / PENDING_REHEARSAL_MARKER
                pending.write_bytes(info.marker())
                schedule_expiry(target, info)
                scheduled = info
                with closing(sqlite3.connect(target / DB_NAME)) as snapshot:
                    backup_readonly(database, snapshot)
                for name in (CONFIG_DIR, ARTIFACTS_DIR):
                    _copy_directory(
                        root / name, target / name, optional=True, blobs=name == ARTIFACTS_DIR
                    )
                pending.rename(target / REHEARSAL_MARKER)
            except BaseException:
                # Creation owns this empty reservation; the lock keeps reset/start away.
                # Keep the pending marker if removal hits a file that cannot be removed.
                with suppress(OSError):
                    _remove_copy(target)
                    if scheduled is not None:
                        cancel_expiry(scheduled.id)
                raise
    except (OSError, sqlite3.Error, SnapshotError) as error:
        raise _error("Could not make the rehearsal snapshot.", error) from error
    return target


def reap_expired(root: Path, *, clock: Clock | None = None) -> bool:
    """Remove this root's rehearsal sibling when its valid marker says it has expired.

    A sibling without a valid marker is never touched. True when an expired copy was removed."""
    copy = copy_path(root)
    try:
        if not copy.exists() or (info := _marker(copy)) is None:
            return False
        if not expire(copy, info.id, clock=clock):
            return False
        cancel_expiry(info.id)
    except (OSError, ChamberlainError):
        return False
    return not copy.exists()


def _copy_directory(
    source: Path, target: Path, *, optional: bool = False, blobs: bool = False
) -> None:
    try:
        check_plain_path(source, directory=True)
    except FileNotFoundError:
        if optional:
            return
        raise
    target.mkdir()
    for entry in source.iterdir():
        destination = target / entry.name
        if stat.S_ISDIR(entry.lstat().st_mode):
            _copy_directory(entry, destination, blobs=blobs)
        elif blobs:
            # Content-addressed and read-only: another name for the same bytes is harmless.
            _check_blob(entry)
            shutil.copyfile(entry, destination)
        else:
            check_plain_path(entry, directory=False)
            shutil.copyfile(entry, destination)


def _check_blob(path: Path) -> None:
    """A blob may have several names, but never be a link, junction or special file."""
    info = path.lstat()
    if is_link(info) or not stat.S_ISREG(info.st_mode):
        raise _error(f"A rehearsal needs an ordinary file at {path}.")


def reset(copy: Path) -> None:
    """Withdraw access and remove a verified rehearsal, including a partial copy."""
    root = _removal_path(copy)
    # Validate before making any lock next to a caller-supplied path, then recheck under lock.
    if _marker(root) is None:
        raise _error("Reset requires a verified rehearsal copy.")
    try:
        with _lifecycle_lock(root):
            info = _marker(root)
            if info is None:
                raise _error("Reset requires a verified rehearsal copy.")
            _remove_copy(root)
            cancel_expiry(info.id)
    except OSError as error:
        raise _error("Close the rehearsal viewer and retry reset.", error) from error


def expire(copy: Path, generation: str, *, clock: Clock | None = None) -> bool:
    """Remove the scheduled generation when due; return False if the clock is still early."""
    root = _removal_path(copy)
    info = _marker(root)
    if info is None or info.id != generation:
        return True
    try:
        with _lifecycle_lock(root):
            info = _marker(root)
            if info is None or info.id != generation:
                return True
            if (clock or SystemClock()).now() < info.expires_at:
                return False
            _remove_copy(root)
    except OSError as error:
        raise _error("Could not remove the expired rehearsal.", error) from error
    return True


def _removal_path(path: Path) -> Path:
    root = absolute_path(refuse_inside_checkout(path))
    if not root.name.casefold().endswith(REHEARSAL_SUFFIX) or root.resolve() != root:
        raise _error("Reset requires a verified rehearsal copy.")
    return root


def _marker(root: Path) -> RehearsalInfo | None:
    return read_rehearsal_marker(root) or read_rehearsal_marker(root, pending=True)


def _remove_copy(root: Path) -> None:
    check_plain_path(root, directory=True)
    if root.resolve(strict=True) != root:
        raise _error("Reset requires a verified rehearsal copy.")
    pending = root / PENDING_REHEARSAL_MARKER
    active = root / REHEARSAL_MARKER
    if active.exists():
        active.rename(pending)
    for item in root.iterdir():
        if item == pending:
            continue
        _remove_tree(item)
    marker = pending.read_bytes() if pending.exists() else None
    pending.unlink(missing_ok=True)
    try:
        root.rmdir()
    except OSError:
        if marker is not None:
            pending.write_bytes(marker)
        raise


def _remove_tree(path: Path) -> None:
    info = path.lstat()
    if not stat.S_ISDIR(info.st_mode):
        path.unlink()
        return
    if not is_link(info):
        for child in path.iterdir():
            _remove_tree(child)
    path.rmdir()


@contextmanager
def _lifecycle_lock(root: Path) -> Generator[None]:
    """Serialize lifecycle operations, including a scheduler firing during a manual reset."""
    path = root.with_name(f".{root.name}.lock")
    with suppress(FileNotFoundError):
        check_plain_path(path, directory=False)
    # Keep this empty sibling inode stable. Removing it would race another process's open.
    with path.open("a+b") as stream:
        try:
            if os.name == "nt":
                _LOCK.locking(stream.fileno(), _LOCK.LK_NBLCK, 1)
            else:
                _LOCK.flock(stream.fileno(), _LOCK.LOCK_EX | _LOCK.LOCK_NB)
        except OSError as error:
            raise _error("Another rehearsal lifecycle command is in progress.") from error
        yield  # Closing the handle releases the lock, even if the operation failed.


def _error(message: str, error: Exception | None = None) -> ChamberlainError:
    return ChamberlainError(
        ErrorCode.CONFIG_INVALID, message, field="data", detail=str(error)[:300] if error else ""
    )


def _expire_task(root: Path, generation: str) -> int:
    if not expire(root, generation):
        return 1
    cancel_expiry(generation)
    return 0


if __name__ == "__main__":
    sys.exit(_expire_task(Path(sys.argv[1]), sys.argv[2]))
