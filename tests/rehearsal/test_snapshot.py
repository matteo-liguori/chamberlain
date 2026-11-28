"""The copied root cannot write through to, or be confused with, the live root (S-21)."""

import os
from contextlib import closing
from pathlib import Path

import pytest

from chamberlain.connections import rehearsal
from chamberlain.dataroot import REHEARSAL_MARKER, is_rehearsal, rehearsal_info
from chamberlain.ports.clock import ManualClock
from chamberlain.schema.errors import ChamberlainError
from chamberlain.store.db import DB_NAME, connect


@pytest.fixture(autouse=True)
def _no_system_tasks(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(rehearsal, "schedule_expiry", lambda *_: None)
    monkeypatch.setattr(rehearsal, "cancel_expiry", lambda *_: None)


@pytest.fixture
def live(tmp_path: Path) -> Path:
    root = tmp_path.resolve() / "private data"
    root.mkdir()
    with closing(connect(root / DB_NAME)) as db:
        db.execute("CREATE TABLE notes (body TEXT)")
    return root


def test_copy_uses_live_wal_and_preserves_only_independent_private_files(live: Path) -> None:
    inputs = {
        "config/connections.yml": b"synthetic config",
        "artifacts/ab/blob": b"synthetic artifact",
        "run/viewer-browser/secret": b"viewer token",
        "backups/old.sqlite3": b"old store",
        "leases/open.txt": b"unexpired lease",
        "logs/debug.log": b"debug information",
    }
    for relative, contents in inputs.items():
        path = live / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(contents)
    with closing(connect(live / DB_NAME)) as db:
        db.execute("PRAGMA wal_autocheckpoint = 0")
        db.execute("INSERT INTO notes VALUES ('committed only in WAL')")
        original_db = (live / DB_NAME).read_bytes()
        original_wal = (live / f"{DB_NAME}-wal").read_bytes()
        copy = rehearsal.start(live)
        assert copy == live.with_name(f"{live.name}-rehearsal")
        assert {entry.name for entry in copy.iterdir()} == {
            "config",
            "artifacts",
            DB_NAME,
            REHEARSAL_MARKER,
        }
        with closing(connect(copy / DB_NAME)) as copied_db:
            assert copied_db.execute("SELECT body FROM notes").fetchone()[0] == (
                "committed only in WAL"
            )
            copied_db.execute("UPDATE notes SET body = 'changed only in rehearsal'")
        for relative in ("config/connections.yml", "artifacts/ab/blob"):
            path = copy / relative
            assert path.read_bytes() == inputs[relative]
            path.write_bytes(b"only the rehearsal changed")
            assert (live / relative).read_bytes() == inputs[relative]
        assert (live / DB_NAME).read_bytes() == original_db
        assert (live / f"{DB_NAME}-wal").read_bytes() == original_wal
        assert db.execute("SELECT body FROM notes").fetchone()[0] == "committed only in WAL"


def test_reset_refuses_live_or_mismatched_roots_and_never_claims_a_replacement(live: Path) -> None:
    assert not is_rehearsal(live)
    clock = ManualClock()
    copy = rehearsal.start(live, clock=clock)
    clock.advance(hours=23, minutes=59)
    info = rehearsal_info(copy, clock=clock)
    assert info is not None
    assert info.of == live
    (live / REHEARSAL_MARKER).write_bytes((copy / REHEARSAL_MARKER).read_bytes())
    with pytest.raises(ChamberlainError, match="verified rehearsal"):
        rehearsal.reset(live)
    (live / REHEARSAL_MARKER).unlink()
    assert (live / DB_NAME).is_file()
    assert not rehearsal.expire(copy, info.id, clock=clock)
    clock.advance(minutes=1)
    with pytest.raises(ChamberlainError, match="expired after 24 hours"):
        rehearsal_info(copy, clock=clock)
    assert rehearsal.expire(copy, info.id, clock=clock)
    assert not copy.exists()
    with pytest.raises(ChamberlainError, match="missing"):
        rehearsal_info(copy, clock=clock)
    assert rehearsal.start(live, clock=clock) == copy
    assert rehearsal.expire(copy, info.id, clock=clock)
    assert copy.is_dir()
    rehearsal.reset(copy)
    assert not copy.exists()
    assert (live / DB_NAME).is_file()


def test_linked_config_fails_without_exposing_a_partial_copy(live: Path) -> None:
    external = live.parent / "external.txt"
    external.write_bytes(b"outside data")
    config = live / "config"
    config.mkdir()
    os.link(external, config / "linked-data.txt")
    with pytest.raises(ChamberlainError, match="ordinary file"):
        rehearsal.start(live)
    assert not rehearsal.copy_path(live).exists()
    assert external.read_bytes() == b"outside data"


def test_interrupted_removal_withdraws_access_but_can_retry(live: Path, monkeypatch) -> None:
    copy = rehearsal.start(live)
    with monkeypatch.context() as patch:

        def locked(_: Path) -> None:
            raise PermissionError("synthetic open Windows handle")

        patch.setattr(rehearsal, "_remove_tree", locked)
        with pytest.raises(ChamberlainError, match="retry reset"):
            rehearsal.reset(copy)
    with pytest.raises(ChamberlainError, match="being prepared or removed"):
        rehearsal_info(copy)
    rehearsal.reset(copy)
    assert not copy.exists()
