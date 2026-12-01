"""Planning runs: which passes are due now, and what became of the ones in flight.

Contract: docs/contracts/07-attention.md (`schedule.pass_due`, A-10, R10). `plan_runs` is a
tick step that runs on every call, before detection, so a pass that has come due is an
event in the same call. Attention raises the event from the `runs` rows; nothing here
writes `events`.

A run is `due` from its time, `running` once a scheduled session has started, then
`finished` (the pass kept its report), `incomplete` (it ended without one) or `missed`
(its day ended first, it was noticed too late, or a newer or just-started pass of its day made
it unnecessary: `MIN_PASS_GAP`). Daily reports stay live until
the next day's first pass starts. Legacy layout reports freeze at the next pass. The wake adapter
starts the scheduled session with `scheduled_day` set to the run's `day`; a session from another
local day is stopped by the guard in attention (R10), so a late wake never works a stale
day.
"""

import logging
import sqlite3
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from chamberlain.app.context import Context
from chamberlain.attention.repo import end_session
from chamberlain.attention.sessions import configured_zone
from chamberlain.domain.handles import HandleKind, new_handle
from chamberlain.domain.timefmt import parse, ts
from chamberlain.limits import SESSION_IDLE_HOURS
from chamberlain.runs import compose, dispatch_repo, repo
from chamberlain.runs.dispatch_repo import Dispatch
from chamberlain.runs.models import RunRow, RunState, ScheduleRow
from chamberlain.runs.read_state import finish_report_reads
from chamberlain.runs.reports import store_report
from chamberlain.runs.schedule import REHEARSAL_AGENT, REHEARSAL_SCHEDULE, due_instant
from chamberlain.runs.stages import Plan
from chamberlain.runs.template import load_template
from chamberlain.runs.tuning import MAX_LATE, MIN_PASS_GAP, STAGE_GRACE, earliest_retained_run_day
from chamberlain.schema.safelog import log_failure
from chamberlain.store.db import transaction
from chamberlain.store.migrate import stamp
from chamberlain.writes.repo import session_has_active_lease

log = logging.getLogger("chamberlain.runs")

INCOMPLETE_REPORT = (
    "This pass ended without a report from the assistant. Nothing was lost: check the "
    "activity log for what it did before it stopped, and treat the pass as not covered."
)


def local_day(ctx: Context, zone: str) -> str:
    """Today's date in `zone`."""
    return ctx.clock.now().astimezone(ZoneInfo(zone)).date().isoformat()


def report_zone(ctx: Context) -> ZoneInfo:
    """Civil-time zone shared by daily report ownership and the viewer."""
    return configured_zone(ctx.data_root) or ZoneInfo("Europe/London")


def _record_occurrences(ctx: Context, schedule: ScheduleRow, now: datetime, earliest: date) -> None:
    zone = ZoneInfo(schedule.zone)
    today = now.astimezone(zone).date()
    # A newly recorded schedule or upgraded store has no basis for earlier history.
    observed = parse(schedule.last_planned_at) if schedule.last_planned_at else now
    created = parse(schedule.created_at) if schedule.created_at else None
    first = min(today, max(earliest, observed.astimezone(zone).date()))
    for offset in range((today - first).days + 1):
        occurrence_day = first + timedelta(days=offset)
        if occurrence_day.isoweekday() not in schedule.weekdays:
            continue
        day = occurrence_day.isoformat()
        due = due_instant(schedule.at_local, day, zone)
        stale = occurrence_day < today
        if due > now or (stale and due <= observed):
            continue
        if (created is not None and due < created) or repo.run_for_day(ctx.db, schedule.name, day):
            continue
        missed = stale or now - due > MAX_LATE
        repo.insert_run(
            ctx.db,
            handle=new_handle(HandleKind.RUN),
            schedule=schedule.name,
            day=day,
            state=(RunState.MISSED if missed else RunState.DUE).value,
            due_at=ts(due),
            finished_at=ts(now) if missed else None,
        )


def _create_due(ctx: Context, now: datetime) -> None:
    earliest = earliest_retained_run_day(now)
    planned_at = ts(now)
    for schedule in repo.schedules(ctx.db):
        if not schedule.enabled or (ctx.dispatch_passes and schedule.paused):
            if schedule.last_planned_at is not None:
                repo.set_last_planned_at(ctx.db, schedule.name, None)
            continue
        _record_occurrences(ctx, schedule, now, earliest)
        if schedule.last_planned_at is None or schedule.last_planned_at < planned_at:
            repo.set_last_planned_at(ctx.db, schedule.name, planned_at)


def _close_old_days(ctx: Context) -> None:
    zones = {schedule.name: schedule.zone for schedule in repo.schedules(ctx.db)}
    open_runs = repo.runs_in_states(ctx.db, (RunState.DUE.value, RunState.RUNNING.value))
    for run in open_runs:
        zone = zones.get(run.schedule)
        if zone is None or run.day >= local_day(ctx, zone):
            continue
        state = RunState.MISSED if run.state is RunState.DUE else RunState.INCOMPLETE
        repo.set_run_state(ctx.db, run.handle, state.value, finished_at=stamp(ctx.clock))


def _day_end(day: str, zone: ZoneInfo) -> str:
    """The instant the local day `day` ends, as a stored timestamp."""
    return ts(datetime.fromisoformat(day).replace(tzinfo=zone) + timedelta(days=1))


def _attach_sessions(ctx: Context) -> list[RunRow]:
    """Due passes whose scheduled session has started become `running`. Returns them."""
    started: list[RunRow] = []
    zones = {schedule.name: schedule.zone for schedule in repo.schedules(ctx.db)}
    for run in repo.runs_in_states(ctx.db, (RunState.DUE.value,)):
        zone = zones.get(run.schedule)
        if zone is None:
            continue
        match = repo.scheduled_session_between(
            ctx.db,
            run.due_at,
            _day_end(run.day, ZoneInfo(zone)),
            agent=REHEARSAL_AGENT if ctx.rehearsal and run.schedule == REHEARSAL_SCHEDULE else None,
        )
        if match is None:
            continue
        session, started_at = match
        _link_report(ctx, run, started_at)
        repo.set_run_state(
            ctx.db,
            run.handle,
            RunState.RUNNING.value,
            started_at=started_at,
            session=session,
        )
        started.append(run)
    return started


def attach_dispatch(
    ctx: Context, run: RunRow, attempt: Dispatch, session: str, started_at: str
) -> RunRow | None:
    """Join an exact queued attempt to its new session within the start transaction."""
    live = repo.live_run(ctx.db)
    if run.report_owner is None:
        _link_report(ctx, run, started_at)
    repo.start_dispatched_run(ctx.db, run.handle, session, started_at)
    dispatch_repo.mark_started(ctx.db, attempt.token, session)
    return (
        live if live is not None and live.report_day is None and live.handle != run.handle else None
    )


def freeze_legacy(ctx: Context, run: RunRow) -> None:
    try:
        compose.freeze(ctx, run)
    except Exception:
        log_failure(log, "freezing the report of %s failed", run.handle)


def _link_report(ctx: Context, run: RunRow, started_at: str) -> None:
    zone = report_zone(ctx)
    day = parse(started_at).astimezone(zone).date().isoformat()
    prior = repo.live_run(ctx.db)
    owner = repo.daily_report_owner(ctx.db, day)
    if prior is not None and prior.report_day is not None and prior.report_day != day:
        repo.freeze_daily_report(ctx.db, prior.handle, started_at)
    if owner is not None or load_template(ctx.data_root)[0].version == 2:
        repo.link_daily_report(
            ctx.db,
            run.handle,
            day=day,
            zone=zone.key if owner is None else (owner.report_zone or zone.key),
            owner=run.handle if owner is None else owner.handle,
        )


def _folded(db: sqlite3.Connection, run: RunRow, now: datetime) -> bool:
    """Another pass of this day started less than `MIN_PASS_GAP` before this one's time or now."""
    edge = ts(min(parse(run.due_at), now) - MIN_PASS_GAP)
    return any(started > edge for started in repo.started_times(db, run.day, run.handle))


def _miss_late(ctx: Context, now: datetime) -> None:
    """Waiting passes that would add nothing are marked `missed`, quietly.

    A pass is missed when it waited more than `MAX_LATE`, when a newer pass of its day is also
    waiting, or when another pass of its day started within `MIN_PASS_GAP` (see tuning.py).
    A run with a queued prompt is left alone, so a manual "Run now" is never cancelled under the
    owner. Nothing here tells the owner or the agent: run times are in the runs table.
    """
    pending = dispatch_repo.pending(ctx.db)
    waiting = repo.runs_in_states(ctx.db, (RunState.DUE.value,))
    newest = {run.day: run.handle for run in waiting}  # ordered by due time: the last one wins
    for run in waiting:
        if pending is not None and pending.run == run.handle:
            continue
        skip = not ctx.rehearsal and (newest[run.day] != run.handle or _folded(ctx.db, run, now))
        if skip or now - parse(run.due_at) > MAX_LATE:
            repo.set_run_state(
                ctx.db, run.handle, RunState.MISSED.value, finished_at=stamp(ctx.clock)
            )


def _ended_by_desktop(ctx: Context) -> dict[str, Dispatch]:
    """Read Codex logs before taking the store's write lock."""
    probe = ctx.dispatch_turn_ended
    ended: dict[str, Dispatch] = {}
    if probe is None or not ctx.dispatch_passes or ctx.rehearsal:
        return ended
    for run in repo.runs_in_states(ctx.db, (RunState.RUNNING.value,)):
        if run.session is None or repo.report_kept_at(ctx.db, run.handle) is not None:
            continue
        attempt = dispatch_repo.started_attempt(ctx.db, run.handle, run.session)
        if attempt is not None and probe(attempt.thread, attempt.token, run.session):
            if _stages_may_follow(ctx, attempt, run.session):
                continue
            ended[run.handle] = attempt
    return ended


def _stages_may_follow(ctx: Context, attempt: Dispatch, session: str) -> bool:
    """A pass of several queued turns is not over when the turn that started it ends: the others
    run after it, in the same session. Such a pass is settled by the desktop only once its session
    has been quiet for `STAGE_GRACE`, and otherwise by the ordinary idle end."""
    if not attempt.plan or Plan.loads(attempt.plan).queued_turns < 2:
        return False
    quiet_edge = ts(ctx.clock.now() - STAGE_GRACE)
    return not repo.session_has_ended(ctx.db, session, quiet_edge)


def _settle_running(
    ctx: Context, now: datetime, desktop_ended: dict[str, Dispatch]
) -> tuple[list[RunRow], list[RunRow]]:
    """Finish runs that have a report; end running ones whose session is gone.

    Returns `(finished, ended)`: the runs that just got a report, and those that ended without.
    """
    idle_edge = ts(now - timedelta(hours=SESSION_IDLE_HOURS))
    finished: list[RunRow] = []
    ended: list[RunRow] = []
    for run in repo.runs_in_states(ctx.db, (RunState.DUE.value, RunState.RUNNING.value)):
        kept = repo.report_kept_at(ctx.db, run.handle)
        if kept is not None:
            # A pass ends with its report, so the run's logged time is when that was kept,
            # not when this tick happened to notice.
            repo.set_run_state(ctx.db, run.handle, RunState.FINISHED.value, finished_at=kept)
            finished.append(run)
            continue
        if run.state is not RunState.RUNNING:
            continue
        session = run.session
        if session is not None and not repo.session_has_ended(ctx.db, session, idle_edge):
            attempt = desktop_ended.get(run.handle)
            if (
                attempt is None
                or attempt != dispatch_repo.started_attempt(ctx.db, run.handle, session)
                or session_has_active_lease(ctx.db, session, ts(now))
            ):
                continue
            end_session(ctx.db, session, stamp(ctx.clock))
        repo.set_run_state(
            ctx.db, run.handle, RunState.INCOMPLETE.value, finished_at=stamp(ctx.clock)
        )
        ended.append(run)
    return finished, ended


def _keep_outlines(ctx: Context) -> None:
    """Every pass being worked gets the outline of what its report should hold."""
    for run in repo.runs_in_states(ctx.db, (RunState.RUNNING.value,)):
        compose.ensure_outline(ctx, run)


def plan_runs(ctx: Context) -> None:
    """The tick step (an `always` tick step). It may raise; the tick logs and goes on."""
    now = ctx.clock.now()
    desktop_ended = _ended_by_desktop(ctx)
    with transaction(ctx.db):
        if not ctx.rehearsal:
            _create_due(ctx, now)
        live = repo.live_run(ctx.db)
        started = [] if ctx.dispatch_passes else _attach_sessions(ctx)
        _miss_late(ctx, now)
        finished, ended = _settle_running(ctx, now, desktop_ended)
        _close_old_days(ctx)
    if started and live is not None and live.report_day is None:
        freeze_legacy(ctx, live)
    for run in ended:
        if run.report_day is not None or ctx.dispatch_passes:
            continue
        try:
            store_report(ctx, run.handle, INCOMPLETE_REPORT)
        except Exception:
            log_failure(log, "storing the report of %s failed", run.handle)
    finish_report_reads(ctx)
    for run in [*finished, *ended]:
        if run.report_day is not None:
            continue
        try:
            compose.settle_snapshot(ctx, run)
        except Exception:
            log_failure(log, "composing the report of %s failed", run.handle)
    try:
        _keep_outlines(ctx)
    except Exception:
        log_failure(log, "keeping a report outline failed")


def due_passes(ctx: Context) -> list[dict[str, str]]:
    """What a wake adapter needs to start a scheduled session: handle, schedule, kind, day.

    One pass at a time: the oldest due pass, and none while another is being worked. Two
    passes never share a session; the next one is listed once the first has its report.
    """
    kinds = {schedule.name: schedule.kind.value for schedule in repo.schedules(ctx.db)}
    if repo.runs_in_states(ctx.db, (RunState.RUNNING.value,)):
        return []
    runs = repo.runs_in_states(ctx.db, (RunState.DUE.value,))[:1]
    return [
        {
            "run": run.handle,
            "schedule": run.schedule,
            "kind": kinds.get(run.schedule, ""),
            "day": run.day,
        }
        for run in runs
    ]
