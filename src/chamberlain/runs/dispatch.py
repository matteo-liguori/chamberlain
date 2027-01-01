"""Local policy for claiming and starting a Desktop-dispatched pass."""

from datetime import date, datetime, timedelta
from typing import Literal
from uuid import uuid4
from zoneinfo import ZoneInfo

from chamberlain.app.context import Context
from chamberlain.attention.models import SessionRow
from chamberlain.attention.repo import get_session, scheduled_pass_in_progress
from chamberlain.attention.sessions import (
    configured_zone,
    is_stale_scheduled,
    pass_stop,
    stop_error,
)
from chamberlain.domain.handles import HandleKind, new_handle
from chamberlain.domain.timefmt import local_date, parse, ts
from chamberlain.limits import SESSION_IDLE_HOURS
from chamberlain.runs import dispatch_repo, repo
from chamberlain.runs.dispatch_repo import Dispatch
from chamberlain.runs.models import RunRow, RunState, ScheduleRow
from chamberlain.runs.schedule import due_instant
from chamberlain.runs.tuning import MAX_LATE
from chamberlain.schema.errors import ChamberlainError, ErrorCode
from chamberlain.schema.tools import StartRequest
from chamberlain.store.migrate import stamp
from chamberlain.writes.repo import has_operation_since


def enabled(ctx: Context) -> bool:
    return ctx.dispatch_passes


def guard_start(ctx: Context, request: StartRequest) -> None:
    token = request.scheduled_dispatch
    if token is not None and (
        not enabled(ctx) or request.purpose != "scheduled" or request.resume is not None
    ):
        raise pass_stop("This scheduled dispatch cannot start.")
    if not enabled(ctx) or request.purpose != "scheduled":
        return
    if token is not None:
        validate_start(ctx, token, request.scheduled_day)
        return
    if request.resume is not None and dispatch_repo.started_session_zone(ctx.db, request.resume):
        row = get_session(ctx.db, request.resume)
        idle_edge = ts(ctx.clock.now() - timedelta(hours=SESSION_IDLE_HOURS))
        if row is not None and row.ended_at is None and row.last_seen_at >= idle_edge:
            return
    raise pass_stop(
        "Chamberlain controls scheduled passes for this profile. Stop this automation pass."
    )


def session_zone(ctx: Context, session: str | None) -> ZoneInfo | None:
    """Use the schedule's zone for a session bound to an exact dispatch."""
    if session is not None and (zone := dispatch_repo.started_session_zone(ctx.db, session)):
        return ZoneInfo(zone)
    return configured_zone(ctx.data_root)


def refuse_stale(ctx: Context, session: str) -> SessionRow | None:
    """The session, unless it is a scheduled run of an earlier day, which must stop (R10)."""
    row = get_session(ctx.db, session)
    if (
        row is not None
        and row.purpose == "scheduled"
        and is_stale_scheduled(row, ctx.clock, session_zone(ctx, row.handle))
    ):
        raise stop_error()
    return row


def today(ctx: Context, schedule: ScheduleRow) -> date:
    return local_date(ctx.clock.now(), ZoneInfo(schedule.zone))


def schedule_named(ctx: Context, name: str) -> ScheduleRow:
    for schedule in repo.schedules(ctx.db):
        if schedule.name == name:
            return schedule
    raise ChamberlainError(ErrorCode.REQUEST_UNKNOWN_HANDLE, "There is no such schedule.")


def current_window(ctx: Context, schedule: ScheduleRow, run: RunRow) -> bool:
    now = ctx.clock.now()
    due = parse(run.due_at)
    return (
        schedule.enabled
        and local_date(now, ZoneInfo(schedule.zone)).isoformat() == run.day
        and due <= now <= due + MAX_LATE
    )


def retryable(ctx: Context, schedule: ScheduleRow, run: RunRow) -> bool:
    return (
        enabled(ctx)
        and run.state is RunState.INCOMPLETE
        and run.session is not None
        and run.started_at is not None
        and current_window(ctx, schedule, run)
        and repo.report_kept_at(ctx.db, run.handle) is None
        and not repo.started_after(ctx.db, run)
        and repo.session_has_ended(
            ctx.db, run.session, ts(ctx.clock.now() - timedelta(hours=SESSION_IDLE_HOURS))
        )
        and not has_operation_since(ctx.db, run.started_at, run.session)
    )


def manual_due(ctx: Context, schedule: ScheduleRow) -> datetime | None:
    now = ctx.clock.now()
    zone = ZoneInfo(schedule.zone)
    day = local_date(now, zone)
    due = due_instant(schedule.at_local, day.isoformat(), zone)
    if not schedule.enabled or day.isoweekday() not in schedule.weekdays or now - due > MAX_LATE:
        return None
    return min(due, now)


OwnerAction = Literal["run_now", "retry"]
"""What the owner can ask of a pass in the viewer."""


def run_now_allowed(ctx: Context, schedule: ScheduleRow) -> bool:
    if not enabled(ctx) or manual_due(ctx, schedule) is None:
        return False
    day = today(ctx, schedule).isoformat()
    run = repo.run_for_day(ctx.db, schedule.name, day)
    return run is None or run.state is RunState.DUE


def get_or_create_run_now(ctx: Context, schedule: ScheduleRow) -> RunRow:
    due = manual_due(ctx, schedule)
    if due is None:
        raise ChamberlainError(
            ErrorCode.OPERATION_ALREADY_SETTLED, "This pass is outside its scheduling window."
        )
    day = today(ctx, schedule).isoformat()
    run = repo.run_for_day(ctx.db, schedule.name, day)
    if run is None:
        repo.insert_run(
            ctx.db,
            handle=new_handle(HandleKind.RUN),
            schedule=schedule.name,
            day=day,
            state=RunState.DUE,
            due_at=ts(due),
            finished_at=None,
        )
        run = repo.run_for_day(ctx.db, schedule.name, day)
        assert run is not None
    return run


def can_start(ctx: Context, attempt: Dispatch) -> bool:
    run = repo.get_run(ctx.db, attempt.run)
    return run is not None and valid_start(ctx, run, attempt)


def active_dispatch(ctx: Context) -> Dispatch | None:
    """Expire deliveries that can no longer start. Any surviving prompt will be refused."""
    attempt = dispatch_repo.pending(ctx.db)
    if attempt is None or can_start(ctx, attempt):
        return attempt
    dispatch_repo.expire(ctx.db, attempt.token)
    return None


def release_for_switch(ctx: Context) -> str | None:
    """A pass queued to one agent's chat is never run by the other. Switching agents expires it,
    so the next tick can send the pass to the new agent and a late start in the old chat is
    refused (A-49). Returns the run that was released."""
    attempt = dispatch_repo.pending(ctx.db)
    if attempt is None:
        return None
    dispatch_repo.expire(ctx.db, attempt.token)
    return attempt.run


def valid_start(ctx: Context, run: RunRow, attempt: Dispatch) -> bool:
    schedule = schedule_named(ctx, run.schedule)
    if attempt.state not in ("uncertain", "queued") or not current_window(ctx, schedule, run):
        return False
    if attempt.previous_session is None:
        return run.state is RunState.DUE
    return run.session == attempt.previous_session and retryable(ctx, schedule, run)


def validate_start(ctx: Context, token: str, day: str | None) -> tuple[RunRow, Dispatch]:
    attempt = dispatch_repo.find(ctx.db, token)
    run = None if attempt is None else repo.get_run(ctx.db, attempt.run)
    if (
        attempt is None
        or run is None
        or day != run.day
        or not valid_start(ctx, run, attempt)
        or scheduled_pass_in_progress(ctx.db)
    ):
        raise pass_stop("This scheduled dispatch can no longer start. Stop this pass.")
    return run, attempt


def reserve(ctx: Context, run: RunRow, thread: str, plan: str | None = None) -> Dispatch:
    """Persist before contacting Codex. A process crash leaves an uncertain delivery."""
    attempt = Dispatch(
        uuid4().hex,
        run.handle,
        thread,
        "uncertain",
        stamp(ctx.clock),
        None,
        run.session,
        run.started_at,
        run.finished_at,
        plan,
    )
    dispatch_repo.reserve(ctx.db, attempt)
    return attempt
