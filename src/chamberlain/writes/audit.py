"""The audit log (G-20, G-22): one row per write, grant change and sweep, append-only.

The database refuses to change a row. Rows older than `AUDIT_DAYS` are deleted by the tick.
"""

import sqlite3
from datetime import timedelta

from chamberlain.domain.timefmt import ts
from chamberlain.limits import AUDIT_DAYS
from chamberlain.ports.clock import Clock
from chamberlain.store.db import transaction
from chamberlain.store.migrate import stamp
from chamberlain.writes import repo

SUMMARY_MAX = 240


class AuditLog:
    """The audit log bound to one connection and clock."""

    def __init__(self, db: sqlite3.Connection, clock: Clock) -> None:
        self._db = db
        self._clock = clock

    def append(
        self,
        *,
        actor: str,
        kind: str,
        subject: str | None,
        summary: str,
        payload_sha256: str | None = None,
    ) -> int:
        """Append one row inside the caller's transaction and return its `seq`."""
        text = " ".join(summary.split())[:SUMMARY_MAX]
        return repo.audit_insert(
            self._db, stamp(self._clock), actor, kind, subject, text, payload_sha256
        )


def prune(db: sqlite3.Connection, clock: Clock, audit: AuditLog) -> int:
    """Delete rows older than the audit window and record how many (G-22)."""
    cutoff = ts(clock.now() - timedelta(days=AUDIT_DAYS))
    with transaction(db):
        count = repo.audit_delete_before(db, cutoff)
        if count:
            audit.append(
                actor="system:tick",
                kind="sweep",
                subject=None,
                summary=f"Deleted {count} audit rows older than {AUDIT_DAYS} days.",
            )
    return count
