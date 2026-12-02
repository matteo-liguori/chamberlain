"""SQL for durable Desktop pass dispatches. Writes join the caller's transaction."""

import json
import sqlite3
from dataclasses import dataclass
from typing import Literal

from chamberlain.store.db import fetch_all, fetch_one, insert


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


def _dispatch(row: sqlite3.Row) -> Dispatch:
    return Dispatch(*row)


def find(db: sqlite3.Connection, token: str) -> Dispatch | None:
    return fetch_one(db, "SELECT * FROM pass_dispatches WHERE token = ?", (token,), _dispatch)


def pending(db: sqlite3.Connection) -> Dispatch | None:
    return fetch_one(
        db,
        "SELECT * FROM pass_dispatches WHERE state IN ('uncertain', 'queued') LIMIT 1",
        (),
        _dispatch,
    )


def reserve(db: sqlite3.Connection, attempt: Dispatch) -> None:
    insert(
        db,
        "pass_dispatches",
        {
            "token": attempt.token,
            "run": attempt.run,
            "thread": attempt.thread,
            "state": attempt.state,
            "reserved_at": attempt.reserved_at,
            "previous_session": attempt.previous_session,
            "previous_started_at": attempt.previous_started_at,
            "previous_finished_at": attempt.previous_finished_at,
            "plan": attempt.plan,
        },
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
    return fetch_one(
        db,
        "SELECT schedules.zone FROM pass_dispatches "
        "JOIN runs ON runs.handle = pass_dispatches.run "
        "JOIN schedules ON schedules.name = runs.schedule "
        "WHERE pass_dispatches.state = 'started' AND pass_dispatches.session = ?",
        (session,),
        lambda row: str(row[0]),
    )


def started_attempt(db: sqlite3.Connection, run: str, session: str) -> Dispatch | None:
    rows = fetch_all(
        db,
        "SELECT * FROM pass_dispatches WHERE run = ? AND session = ? AND state = 'started' LIMIT 2",
        (run, session),
        _dispatch,
    )
    return rows[0] if len(rows) == 1 else None


def started_for_session(db: sqlite3.Connection, session: str) -> Dispatch | None:
    """The dispatch that started this session, with the plan its later stages follow."""
    return fetch_one(
        db,
        "SELECT * FROM pass_dispatches WHERE session = ? AND state = 'started' LIMIT 1",
        (session,),
        _dispatch,
    )


def started_by_token(db: sqlite3.Connection, token: str) -> Dispatch | None:
    return fetch_one(
        db,
        "SELECT * FROM pass_dispatches WHERE token = ? AND state = 'started'",
        (token,),
        _dispatch,
    )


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
