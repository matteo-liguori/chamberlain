"""All SQL of the runs track (S-4). Tables written here: schedules, runs, user_notes.

Contract: docs/contracts/09-storage.md. Tables of other tracks (sessions,
artifacts, artifact_owners) are only read (S-3). Callers wrap writes in
`store.db.transaction`; timestamps arrive as D-7 strings.
"""

import json
import sqlite3
from dataclasses import dataclass

from chamberlain.domain.artifacts import REPORT_OUTLINE_FILENAME
from chamberlain.runs.models import NoteRow, PassKind, ReportUpdate, RunRow, RunState, ScheduleRow
from chamberlain.store.schema import get_state


def _schedule(row: sqlite3.Row) -> ScheduleRow:
    name, kind, at_local, weekdays, zone, enabled, presync, created_at, paused, planned = row
    days = frozenset(int(day) for day in weekdays.split(","))
    return ScheduleRow(
        name,
        PassKind(kind),
        at_local,
        days,
        zone,
        bool(enabled),
        presync,
        created_at,
        bool(paused),
        planned,
    )


_RUN_COLUMNS = (
    "handle, schedule, day, state, due_at, started_at, finished_at, session, "
    "report_day, report_zone, report_owner, report_frozen_at, report_kept_at"
)


def _run(row: sqlite3.Row) -> RunRow:
    handle, schedule, day, state, *rest = row
    return RunRow(handle, schedule, day, RunState(state), *rest)


# --- schedules -----------------------------------------------------------------------------


def upsert_schedule(
    db: sqlite3.Connection,
    *,
    name: str,
    kind: str,
    at_local: str,
    weekdays: str,
    zone: str,
    enabled: bool,
    presync_minutes: int,
    now: str,
) -> None:
    db.execute(
        "INSERT INTO schedules (name, kind, at_local, weekdays, zone, enabled, presync_minutes, "
        "created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT (name) DO UPDATE "
        "SET kind = excluded.kind, at_local = excluded.at_local, weekdays = excluded.weekdays, "
        "zone = excluded.zone, enabled = excluded.enabled, "
        "presync_minutes = excluded.presync_minutes, updated_at = excluded.updated_at, "
        "last_planned_at = CASE WHEN schedules.kind = excluded.kind "
        "AND schedules.at_local = excluded.at_local AND schedules.weekdays = excluded.weekdays "
        "AND schedules.zone = excluded.zone AND schedules.enabled = excluded.enabled "
        "THEN schedules.last_planned_at END",
        (name, kind, at_local, weekdays, zone, int(enabled), presync_minutes, now, now),
    )


def delete_schedule(db: sqlite3.Connection, name: str) -> int:
    return db.execute("DELETE FROM schedules WHERE name = ?", (name,)).rowcount


def schedules(db: sqlite3.Connection) -> list[ScheduleRow]:
    rows = db.execute(
        "SELECT name, kind, at_local, weekdays, zone, enabled, presync_minutes, created_at, "
        "paused, last_planned_at FROM schedules ORDER BY name"
    )
    return [_schedule(row) for row in rows]


def pause_schedule(db: sqlite3.Connection, name: str, *, paused: bool) -> None:
    db.execute(
        "UPDATE schedules SET paused = ?, last_planned_at = NULL WHERE name = ? AND paused != ?",
        (int(paused), name, int(paused)),
    )


def set_last_planned_at(db: sqlite3.Connection, name: str, now: str | None) -> None:
    db.execute(
        "UPDATE schedules SET last_planned_at = ? WHERE name = ?",
        (now, name),
    )


# --- runs ----------------------------------------------------------------------------------


def insert_run(
    db: sqlite3.Connection,
    *,
    handle: str,
    schedule: str,
    day: str,
    state: str,
    due_at: str,
    finished_at: str | None,
) -> bool:
    """Insert one run; False when this schedule already has a run for the day."""
    cursor = db.execute(
        "INSERT OR IGNORE INTO runs (handle, schedule, day, state, due_at, finished_at) "
        "VALUES (?, ?, ?, ?, ?, ?)",
        (handle, schedule, day, state, due_at, finished_at),
    )
    return cursor.rowcount == 1


def run_for_day(db: sqlite3.Connection, schedule: str, day: str) -> RunRow | None:
    row = db.execute(
        f"SELECT {_RUN_COLUMNS} FROM runs WHERE schedule = ? AND day = ?", (schedule, day)
    ).fetchone()
    return None if row is None else _run(row)


def get_run(db: sqlite3.Connection, handle: str) -> RunRow | None:
    row = db.execute(f"SELECT {_RUN_COLUMNS} FROM runs WHERE handle = ?", (handle,)).fetchone()
    return None if row is None else _run(row)


def running_pass_for_session(db: sqlite3.Connection, session: str | None) -> str | None:
    if session is None:
        return None
    row = db.execute(
        "SELECT handle FROM runs WHERE session = ? AND state = 'running' "
        "ORDER BY started_at DESC, handle LIMIT 1",
        (session,),
    ).fetchone()
    return None if row is None else str(row["handle"])


@dataclass(frozen=True)
class CompletedOwnerPass:
    handle: str
    schedule: str
    session: str
    started_at: str
    finished_at: str


def completed_owner_passes(
    db: sqlite3.Connection, after: str, now: str, *, unchecked_toast_only: bool = False
) -> list[CompletedOwnerPass]:
    rows = db.execute(
        "SELECT handle, schedule, session, started_at, finished_at FROM runs "
        "WHERE state = 'finished' AND (? = 0 OR owner_toast_checked_at IS NULL) "
        "AND session IS NOT NULL AND started_at IS NOT NULL AND finished_at BETWEEN ? AND ? "
        "ORDER BY finished_at, handle",
        (unchecked_toast_only, after, now),
    )
    return [CompletedOwnerPass(*row) for row in rows]


def claim_owner_toast(db: sqlite3.Connection, run: str, now: str) -> bool:
    return (
        db.execute(
            "UPDATE runs SET owner_toast_checked_at = ? "
            "WHERE handle = ? AND state = 'finished' AND owner_toast_checked_at IS NULL",
            (now, run),
        ).rowcount
        == 1
    )


def new_open_owner_action_count(db: sqlite3.Connection, run: str, now: str) -> int:
    row = db.execute(
        "SELECT count(*) FROM actions a JOIN cards c ON c.handle = a.card "
        "WHERE a.owner_ask_run = ? AND a.for_owner = 1 AND a.state = 'open' AND c.state = 'open' "
        "AND a.important = 0 AND (a.snooze_until IS NULL OR a.snooze_until <= ?)",
        (run, now),
    ).fetchone()
    return int(row[0])


def runs_in_states(db: sqlite3.Connection, states: tuple[str, ...]) -> list[RunRow]:
    marks = ", ".join("?" for _ in states)
    rows = db.execute(
        f"SELECT {_RUN_COLUMNS} FROM runs WHERE state IN ({marks}) ORDER BY due_at, handle", states
    )
    return [_run(row) for row in rows]


def latest_run_for_schedule(db: sqlite3.Connection, schedule: str) -> RunRow | None:
    row = db.execute(
        f"SELECT {_RUN_COLUMNS} FROM runs WHERE schedule = ? ORDER BY day DESC LIMIT 1",
        (schedule,),
    ).fetchone()
    return None if row is None else _run(row)


def started_times(db: sqlite3.Connection, day: str, excluding: str) -> list[str]:
    """When the other passes of local `day` started."""
    rows = db.execute(
        "SELECT started_at FROM runs WHERE day = ? AND handle <> ? AND started_at IS NOT NULL",
        (day, excluding),
    )
    return [r[0] for r in rows]


def latest_start(db: sqlite3.Connection) -> str | None:
    """When a pass last started a session, or None if none has."""
    row = db.execute("SELECT MAX(started_at) FROM runs").fetchone()
    return None if row[0] is None else str(row[0])


def recent_runs(db: sqlite3.Connection, limit: int) -> list[RunRow]:
    rows = db.execute(
        f"SELECT {_RUN_COLUMNS} FROM runs ORDER BY due_at DESC, handle LIMIT ?", (limit,)
    )
    return [_run(row) for row in rows]


def set_run_state(
    db: sqlite3.Connection,
    handle: str,
    state: str,
    *,
    started_at: str | None = None,
    finished_at: str | None = None,
    session: str | None = None,
) -> None:
    db.execute(
        "UPDATE runs SET state = ?, started_at = COALESCE(?, started_at), "
        "finished_at = COALESCE(?, finished_at), session = COALESCE(?, session) "
        "WHERE handle = ?",
        (state, started_at, finished_at, session, handle),
    )


def start_dispatched_run(db: sqlite3.Connection, run: str, session: str, started_at: str) -> None:
    db.execute(
        "UPDATE runs SET state = 'running', started_at = ?, finished_at = NULL, session = ? "
        "WHERE handle = ?",
        (started_at, session, run),
    )


def started_after(db: sqlite3.Connection, run: RunRow) -> bool:
    return (
        db.execute(
            "SELECT 1 FROM runs WHERE started_at >= ? AND handle <> ? LIMIT 1",
            (run.started_at, run.handle),
        ).fetchone()
        is not None
    )


def live_run(db: sqlite3.Connection) -> RunRow | None:
    """The current daily report owner, or the latest settled legacy pass while it is live."""
    row = db.execute(
        f"SELECT {_RUN_COLUMNS} FROM runs WHERE state IN (?, ?, ?) "
        "ORDER BY CASE WHEN report_day IS NULL THEN due_at ELSE started_at END DESC, "
        "due_at DESC, handle DESC LIMIT 1",
        (RunState.RUNNING.value, RunState.FINISHED.value, RunState.INCOMPLETE.value),
    ).fetchone()
    if row is None:
        return None
    run = _run(row)
    if run.report_day is not None:
        owner = get_run(db, run.report_owner) if run.report_owner else None
        return owner if owner is not None and owner.report_frozen_at is None else None
    if run.state is RunState.RUNNING:
        return None
    frozen = db.execute(
        "SELECT 1 FROM run_reports WHERE run = ? AND frozen_at IS NOT NULL", (run.handle,)
    ).fetchone()
    return None if frozen else run


def daily_report_owner(db: sqlite3.Connection, day: str) -> RunRow | None:
    row = db.execute(
        f"SELECT {_RUN_COLUMNS} FROM runs WHERE report_day = ? AND report_owner = handle",
        (day,),
    ).fetchone()
    return None if row is None else _run(row)


def link_daily_report(db: sqlite3.Connection, run: str, *, day: str, zone: str, owner: str) -> None:
    db.execute(
        "UPDATE runs SET report_day = ?, report_zone = ?, report_owner = ? WHERE handle = ?",
        (day, zone, owner, run),
    )


def freeze_daily_report(db: sqlite3.Connection, owner: str, now: str) -> None:
    db.execute(
        "UPDATE runs SET report_frozen_at = ? WHERE handle = ? AND report_frozen_at IS NULL",
        (now, owner),
    )


def report_passes(db: sqlite3.Connection, owner: str) -> list[RunRow]:
    rows = db.execute(
        f"SELECT {_RUN_COLUMNS} FROM runs WHERE report_owner = ? "
        "ORDER BY started_at, due_at, handle",
        (owner,),
    )
    return [_run(row) for row in rows]


def delete_runs_before(db: sqlite3.Connection, day: str) -> int:
    return db.execute("DELETE FROM runs WHERE day < ?", (day,)).rowcount


def scheduled_session_between(
    db: sqlite3.Connection, since: str, before: str, *, agent: str | None = None
) -> tuple[str, str] | None:
    """The first scheduled session in `[since, before)` that no run owns yet.

    A read of attention's table. One session works one pass, so a session already attached
    to a run is never given to a second one.
    """
    row = db.execute(
        "SELECT handle, started_at FROM sessions WHERE purpose = 'scheduled' AND started_at >= ? "
        "AND started_at < ? AND (? IS NULL OR agent = ?) "
        "AND handle NOT IN (SELECT session FROM runs WHERE session IS NOT NULL) "
        "ORDER BY started_at, handle LIMIT 1",
        (since, before, agent, agent),
    ).fetchone()
    return None if row is None else (str(row["handle"]), str(row["started_at"]))


def session_has_ended(db: sqlite3.Connection, handle: str, idle_edge: str) -> bool:
    row = db.execute(
        "SELECT ended_at, last_seen_at FROM sessions WHERE handle = ?", (handle,)
    ).fetchone()
    if row is None:
        return True
    return row["ended_at"] is not None or str(row["last_seen_at"]) <= idle_edge


# --- reports (artifacts held by a run; a read of memory's tables) --------------------------------


def _reports(db: sqlite3.Connection, run: str) -> list[sqlite3.Row]:
    """The run's live stored items that are reports (not the outline the harness keeps)."""
    return db.execute(
        "SELECT a.handle, a.created_at FROM artifacts a JOIN artifact_owners o "
        "ON o.artifact = a.handle WHERE o.owner_kind = 'run' AND o.owner = ? "
        "AND a.state = 'live' AND a.filename IS NOT ? ORDER BY a.created_at, a.handle",
        (run, REPORT_OUTLINE_FILENAME),
    ).fetchall()


def report_handles(db: sqlite3.Connection, run: str) -> list[str]:
    return [str(row["handle"]) for row in _reports(db, run)]


def runs_with_report_handles(db: sqlite3.Connection, runs: list[str]) -> set[str]:
    """Which of these runs have kept a report of their own."""
    rows = db.execute(
        "SELECT DISTINCT o.owner FROM artifacts a JOIN artifact_owners o "
        "ON o.artifact = a.handle WHERE o.owner_kind = 'run' AND a.state = 'live' "
        "AND a.filename IS NOT ? AND o.owner IN (SELECT value FROM json_each(?))",
        (REPORT_OUTLINE_FILENAME, json.dumps(runs)),
    ).fetchall()
    return {str(row["owner"]) for row in rows}


def report_kept_at(db: sqlite3.Connection, run: str) -> str | None:
    """When this pass first kept its own report or daily report update."""
    row = get_run(db, run)
    if row is not None and row.report_day is not None:
        return row.report_kept_at
    rows = _reports(db, run)
    return str(rows[0]["created_at"]) if rows else None


def report_update(db: sqlite3.Connection, owner: str) -> ReportUpdate | None:
    row = db.execute(
        "SELECT artifact, updated_at, session, pass_run FROM report_updates WHERE owner = ?",
        (owner,),
    ).fetchone()
    return None if row is None else ReportUpdate(*row)


def record_report_update(
    db: sqlite3.Connection, owner: str, artifact: str, now: str, session: str | None
) -> str | None:
    """Record the latest report text and identify the pass on its first update."""
    row = db.execute(
        "SELECT handle FROM runs WHERE report_owner = ? AND session = ? "
        "AND state IN ('running', 'finished')",
        (owner, session),
    ).fetchone()
    pass_run = None if row is None else str(row["handle"])
    db.execute(
        "INSERT INTO report_updates (owner, artifact, updated_at, session, pass_run) "
        "VALUES (?, ?, ?, ?, ?) ON CONFLICT (owner) DO UPDATE SET "
        "artifact = excluded.artifact, updated_at = excluded.updated_at, "
        "session = excluded.session, pass_run = excluded.pass_run",
        (owner, artifact, now, session, pass_run),
    )
    if (
        pass_run is not None
        and db.execute(
            "UPDATE runs SET report_kept_at = ? WHERE handle = ? AND report_kept_at IS NULL",
            (now, pass_run),
        ).rowcount
    ):
        return pass_run
    return None


def record_review_offers(
    db: sqlite3.Connection, run: str, session: str, findings: tuple[int, ...]
) -> None:
    db.execute(
        "INSERT OR IGNORE INTO report_review_offers (run, session, finding) "
        "SELECT r.handle, r.session, f.id FROM runs r CROSS JOIN review_findings f "
        "WHERE r.handle = ? AND r.session = ? AND r.state = 'running' "
        "AND r.report_day IS NOT NULL AND r.report_kept_at IS NULL "
        "AND f.reported_at IS NULL AND f.id IN (SELECT value FROM json_each(?))",
        (run, session, json.dumps(findings)),
    )


def take_review_offers(db: sqlite3.Connection, run: str, session: str) -> list[int]:
    rows = db.execute(
        "DELETE FROM report_review_offers WHERE run = ? AND session = ? RETURNING finding",
        (run, session),
    )
    return [int(row["finding"]) for row in rows]


def outline_handle(db: sqlite3.Connection, run: str) -> str | None:
    row = db.execute(
        "SELECT a.handle FROM artifacts a JOIN artifact_owners o ON o.artifact = a.handle "
        "WHERE o.owner_kind = 'run' AND o.owner = ? AND a.state = 'live' AND a.filename = ? "
        "ORDER BY a.created_at DESC LIMIT 1",
        (run, REPORT_OUTLINE_FILENAME),
    ).fetchone()
    return None if row is None else str(row["handle"])


# --- notes ---------------------------------------------------------------------------------


def insert_note(db: sqlite3.Connection, text: str, now: str, card: str | None) -> int:
    cursor = db.execute(
        "INSERT INTO user_notes (text, created_at, card) VALUES (?, ?, ?)", (text, now, card)
    )
    return int(cursor.lastrowid or 0)


def withdraw_note(db: sqlite3.Connection, note: int) -> NoteRow | None:
    row = db.execute(
        "UPDATE user_notes SET state = 'withdrawn' WHERE id = ? AND state IN ('open', 'withdrawn') "
        "RETURNING id, text, state, created_at, card",
        (note,),
    ).fetchone()
    return None if row is None else NoteRow(*row)


def acknowledge_card_note(db: sqlite3.Connection, note: int, card: str) -> bool:
    return bool(
        db.execute(
            "UPDATE user_notes SET state = 'acknowledged' "
            "WHERE id = ? AND card = ? AND state = 'open'",
            (note, card),
        ).rowcount
    )


def card_notes(db: sqlite3.Connection, card: str) -> list[NoteRow]:
    rows = db.execute(
        "SELECT id, text, state, created_at, card FROM user_notes "
        "WHERE card = ? AND state = 'open' ORDER BY id",
        (card,),
    )
    return [NoteRow(*r) for r in rows]


def pending_card_note(db: sqlite3.Connection, note: int, card: str) -> str | None:
    row = db.execute(
        "SELECT text FROM user_notes WHERE id = ? AND card = ? AND state = 'open'",
        (note, card),
    ).fetchone()
    return None if row is None else str(row["text"])


def has_pending_card_note(db: sqlite3.Connection, card: str) -> bool:
    return (
        db.execute(
            "SELECT 1 FROM user_notes WHERE card = ? AND state = 'open' LIMIT 1", (card,)
        ).fetchone()
        is not None
    )


def notes_since(db: sqlite3.Connection, since: str) -> list[NoteRow]:
    rows = db.execute(
        "SELECT id, text, state, created_at, card FROM user_notes "
        "WHERE card IS NULL AND created_at >= ? ORDER BY id DESC",
        (since,),
    )
    return [NoteRow(*r) for r in rows]


def delete_notes_before(db: sqlite3.Connection, before: str) -> int:
    return db.execute(
        "DELETE FROM user_notes WHERE created_at < ? AND (card IS NULL OR state <> 'open')",
        (before,),
    ).rowcount


@dataclass(frozen=True)
class DueRun:
    """A scheduled pass that is due or in progress (the `runs` table, runs track)."""

    handle: str
    schedule: str
    kind: str
    day: str
    outline: str | None = None
    """The stored item that tells the agent what to write; set once a session works the pass."""
    state: str = "due"
    has_report: bool = False
    report_owner: str | None = None


def due_runs(db: sqlite3.Connection) -> list[DueRun]:
    """Passes that are due or running, oldest first."""
    kinds = {s.name: s.kind.value for s in schedules(db)}
    return [
        DueRun(
            r.handle,
            r.schedule,
            kinds[r.schedule],
            r.day,
            outline_handle(db, r.handle),
            r.state.value,
            report_kept_at(db, r.handle) is not None,
            r.report_owner,
        )
        for r in runs_in_states(db, (RunState.DUE.value, RunState.RUNNING.value))
    ]


def open_notes(db: sqlite3.Connection, since: str) -> list[NoteRow]:
    rows = db.execute(
        "SELECT id, text, state, created_at, card FROM user_notes "
        "WHERE state = 'open' AND (card IS NOT NULL OR created_at >= ?) ORDER BY id",
        (since,),
    )
    return [NoteRow(*r) for r in rows]


def update_tag(db: sqlite3.Connection) -> str | None:
    return get_state(db, "runs.update_tag") or None


def report_counts(db: sqlite3.Connection, runs: list[str]) -> dict[str, int]:
    """How many reports each of these runs has kept (runs with none are absent)."""
    rows = db.execute(
        "SELECT o.owner, count(*) AS n FROM artifacts a JOIN artifact_owners o "
        "ON o.artifact = a.handle WHERE o.owner_kind = 'run' AND a.state = 'live' "
        "AND a.filename IS NOT ? AND o.owner IN (SELECT value FROM json_each(?)) "
        "GROUP BY o.owner",
        (REPORT_OUTLINE_FILENAME, json.dumps(runs)),
    ).fetchall()
    return {str(row["owner"]): int(row["n"]) for row in rows}
