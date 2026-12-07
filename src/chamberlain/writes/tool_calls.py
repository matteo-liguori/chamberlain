"""The `tool_calls` table: one content-free row per tool call (redesign 4.2).

Session, tool, error code and field, reply size, the guidance ids shown, duration. No arguments
and no reply text, so nothing private. Rows go with the audit window (`AUDIT_DAYS`).
"""

import sqlite3
from datetime import timedelta

from chamberlain.domain.timefmt import ts
from chamberlain.limits import AUDIT_DAYS
from chamberlain.ports.clock import Clock


def record(
    db: sqlite3.Connection,
    clock: Clock,
    *,
    session: str | None,
    tool: str,
    error: tuple[str, str | None] | None,
    reply_chars: int,
    guidance: tuple[str, ...],
    ms: int,
) -> None:
    db.execute(
        "INSERT INTO tool_calls (at, session, tool, error_code, error_field, reply_chars, "
        "guidance, ms) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (
            ts(clock.now()),
            session,
            tool,
            error[0] if error else None,
            error[1] if error else None,
            reply_chars,
            ",".join(guidance),
            ms,
        ),
    )


def calls_since(db: sqlite3.Connection, start: str, end: str | None = None) -> list[sqlite3.Row]:
    """Rows from `start` up to (not including) `end`, oldest first."""
    sql = "SELECT * FROM tool_calls WHERE at >= ?" + ("" if end is None else " AND at < ?")
    return db.execute(sql + " ORDER BY id", (start,) if end is None else (start, end)).fetchall()


def prune(db: sqlite3.Connection, clock: Clock) -> int:
    cutoff = ts(clock.now() - timedelta(days=AUDIT_DAYS))
    return db.execute("DELETE FROM tool_calls WHERE at < ?", (cutoff,)).rowcount
