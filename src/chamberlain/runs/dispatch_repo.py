"""SQL for durable Desktop pass dispatches. Writes join the caller's transaction."""

import json
import sqlite3
from dataclasses import dataclass
from typing import Literal


@dataclass(frozen=True)
class Dispatch:
    token: str
    run: str
    thread: str
    state: Literal["uncertain", "queued", "started", "expired"]
    reserved_at: str
    session: str | None
    previous_session: str | None
    previous_started_at: str | None
    previous_finished_at: str | None
    plan: str | None = None
    """The staged plan as JSON (`runs/stages.py`), or None for a one-prompt pass."""


def find(db: sqlite3.Connection, token: str) -> Dispatch | None:
    row = db.execute("SELECT * FROM pass_dispatches WHERE token = ?", (token,)).fetchone()
    return None if row is None else Dispatch(*row)


def pending(db: sqlite3.Connection) -> Dispatch | None:
    row = db.execute(
        "SELECT * FROM pass_dispatches WHERE state IN ('uncertain', 'queued') LIMIT 1"
    ).fetchone()
    return None if row is None else Dispatch(*row)


def reserve(db: sqlite3.Connection, attempt: Dispatch) -> None:
    db.execute(
        "INSERT INTO pass_dispatches "
        "(token, run, thread, state, reserved_at, previous_session, previous_started_at, "
        "previous_finished_at, plan) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            attempt.token,
            attempt.run,
            attempt.thread,
            attempt.state,
            attempt.reserved_at,
            attempt.previous_session,
            attempt.previous_started_at,
            attempt.previous_finished_at,
            attempt.plan,
        ),
    )


def confirm_queue(db: sqlite3.Connection, token: str) -> None:
    db.execute(
        "UPDATE pass_dispatches SET state = 'queued' WHERE token = ? AND state = 'uncertain'",
        (token,),
    )


def queue_did_not_start(db: sqlite3.Connection, token: str) -> None:
    db.execute("DELETE FROM pass_dispatches WHERE token = ? AND state = 'uncertain'", (token,))


def mark_started(db: sqlite3.Connection, token: str, session: str) -> None:
    db.execute(
        "UPDATE pass_dispatches SET state = 'started', session = ? WHERE token = ?",
        (session, token),
    )


def expire(db: sqlite3.Connection, token: str) -> None:
    db.execute("UPDATE pass_dispatches SET state = 'expired' WHERE token = ?", (token,))


def started_session_zone(db: sqlite3.Connection, session: str) -> str | None:
    row = db.execute(
        "SELECT schedules.zone FROM pass_dispatches "
        "JOIN runs ON runs.handle = pass_dispatches.run "
        "JOIN schedules ON schedules.name = runs.schedule "
        "WHERE pass_dispatches.state = 'started' AND pass_dispatches.session = ?",
        (session,),
    ).fetchone()
    return None if row is None else str(row[0])


def started_attempt(db: sqlite3.Connection, run: str, session: str) -> Dispatch | None:
    rows = db.execute(
        "SELECT * FROM pass_dispatches WHERE run = ? AND session = ? AND state = 'started' LIMIT 2",
        (run, session),
    ).fetchall()
    return Dispatch(*rows[0]) if len(rows) == 1 else None


def started_for_session(db: sqlite3.Connection, session: str) -> Dispatch | None:
    """The dispatch that started this session, with the plan its later stages follow."""
    row = db.execute(
        "SELECT * FROM pass_dispatches WHERE session = ? AND state = 'started' LIMIT 1", (session,)
    ).fetchone()
    return None if row is None else Dispatch(*row)


def started_by_token(db: sqlite3.Connection, token: str) -> Dispatch | None:
    row = db.execute(
        "SELECT * FROM pass_dispatches WHERE token = ? AND state = 'started'", (token,)
    ).fetchone()
    return None if row is None else Dispatch(*row)


def previous_attempts(db: sqlite3.Connection, runs: list[str]) -> dict[str, list[dict[str, str]]]:
    """The earlier attempts of each of these runs, in one query (runs with none are absent)."""
    rows = db.execute(
        "SELECT run, previous_started_at AS started_at, previous_finished_at AS finished_at "
        "FROM pass_dispatches WHERE run IN (SELECT value FROM json_each(?)) AND state = 'started' "
        "AND previous_started_at IS NOT NULL AND previous_finished_at IS NOT NULL "
        "ORDER BY previous_started_at",
        (json.dumps(runs),),
    )
    found: dict[str, list[dict[str, str]]] = {}
    for row in rows:
        found.setdefault(row["run"], []).append(
            {"started_at": row["started_at"], "finished_at": row["finished_at"]}
        )
    return found
