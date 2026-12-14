"""The audit log: append-only, pruned by age, never holding bodies or addresses."""

import sqlite3

import pytest

from chamberlain.limits import AUDIT_DAYS
from chamberlain.writes import repo
from chamberlain.writes.audit import AuditLog, prune
from support.write_rig import WriteRig


def fill(rig: WriteRig, count: int) -> None:
    audit = AuditLog(rig.db, rig.clock)
    for index in range(count):
        audit.append(actor="agent:ses_x", kind="tool.call", subject=None, summary=f"row {index}")


def test_g20_the_database_itself_refuses_to_edit_audit_rows(rig: WriteRig) -> None:
    fill(rig, 3)
    with pytest.raises(sqlite3.DatabaseError):
        rig.db.execute("UPDATE audit_log SET summary = 'changed' WHERE seq = 2")


def test_g22_pruning_deletes_only_rows_older_than_the_window_and_says_so(rig: WriteRig) -> None:
    fill(rig, 4)
    rig.clock.advance(hours=24 * (AUDIT_DAYS - 2))
    fill(rig, 3)
    rig.clock.advance(hours=24 * 3)
    assert prune(rig.db, rig.clock, AuditLog(rig.db, rig.clock)) == 4
    rows = repo.audit_rows(rig.db)
    assert [r.summary for r in rows[:-1]] == ["row 0", "row 1", "row 2"]
    assert rows[-1].kind == "sweep"
    assert prune(rig.db, rig.clock, AuditLog(rig.db, rig.clock)) == 0


def test_g21_the_audit_stores_hashes_and_handles_never_bodies_or_addresses(rig: WriteRig) -> None:
    op = rig.ready_send(
        to=("secret.person@example.org",), subject="Private subject", body="TOP-SECRET-BODY"
    )
    rig.engine().do(op.handle)
    dump = " ".join(
        " ".join(str(value) for value in tuple(row))
        for row in rig.db.execute("SELECT * FROM audit_log")
    )
    for forbidden in ("secret.person", "Private subject", "TOP-SECRET-BODY"):
        assert forbidden not in dump
    assert op.handle in dump
