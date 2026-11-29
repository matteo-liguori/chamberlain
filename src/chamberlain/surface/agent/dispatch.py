"""Send each eligible pass to an existing app-owned Desktop conversation."""

import logging
from typing import Literal

from chamberlain.app.context import Context
from chamberlain.attention.repo import scheduled_pass_in_progress
from chamberlain.dataroot import checkout_root
from chamberlain.domain.timefmt import parse
from chamberlain.runs import dispatch as policy
from chamberlain.runs import dispatch_repo, dispatch_status, repo
from chamberlain.runs.dispatch_repo import Dispatch
from chamberlain.runs.models import RunRow, RunState, ScheduleRow
from chamberlain.runs.plan import report_zone
from chamberlain.runs.schedule import pass_prompt
from chamberlain.schema.errors import ChamberlainError, ErrorCode
from chamberlain.store.db import transaction
from chamberlain.surface.agent import app_server
from chamberlain.surface.agent.codex import CodexAdapter, Thread, open_link
from chamberlain.surface.agent.days import DayChats

log = logging.getLogger(__name__)
NEVER_STARTED = "Codex did not start a queued pass. Open the Codex day chat and check it."


def _blocked(message: str) -> ChamberlainError:
    return ChamberlainError(ErrorCode.OPERATION_ALREADY_SETTLED, message)


def _check_available(ctx: Context) -> None:
    if pending := policy.active_dispatch(ctx):
        if pending.state == "uncertain":
            raise ChamberlainError(
                ErrorCode.OPERATION_UNCERTAIN,
                "A pass may already be queued. Check the Codex day chat before continuing.",
            )
        raise _blocked("A pass is already queued in the Codex day chat.")
    if scheduled_pass_in_progress(ctx.db):
        raise _blocked("A scheduled pass is already running.")


def _automatic(ctx: Context) -> tuple[ScheduleRow, RunRow] | None:
    schedules = {s.name: s for s in repo.schedules(ctx.db)}
    for run in repo.runs_in_states(ctx.db, (RunState.DUE.value,)):
        schedule = schedules[run.schedule]
        if not schedule.paused and policy.current_window(ctx, schedule, run):
            return schedule, run
    return None


def _select(
    ctx: Context,
    action: Literal["automatic", "run_now", "retry"],
    target: str,
) -> tuple[ScheduleRow, RunRow | None] | None:
    if action == "automatic":
        return _automatic(ctx)
    if action == "run_now":
        schedule = policy.schedule_named(ctx, target)
        if not policy.run_now_allowed(ctx, schedule):
            raise _blocked("This pass has already run or is outside its scheduling window.")
        return schedule, repo.run_for_day(ctx.db, target, policy.today(ctx, schedule).isoformat())
    run = repo.get_run(ctx.db, target)
    if run is None:
        raise ChamberlainError(ErrorCode.REQUEST_UNKNOWN_HANDLE, "There is no such run.")
    schedule = policy.schedule_named(ctx, run.schedule)
    if not policy.retryable(ctx, schedule, run):
        raise _blocked("This pass cannot be repeated safely. Check its activity in Codex.")
    return schedule, run


def _send(
    ctx: Context,
    days: DayChats,
    run: RunRow,
    schedule: ScheduleRow,
    claim: Dispatch,
    thread: Thread,
    *,
    private: bool,
) -> dict[str, str]:
    late = ctx.clock.now().replace(second=0, microsecond=0) > parse(run.due_at)
    prompt = pass_prompt(
        schedule.name,
        schedule.kind.value,
        schedule.zone,
        day=run.day,
        dispatch_token=claim.token,
        late=late,
    )
    try:
        if private:
            days.adapter.require_login()
            app_server.run_remote(
                days.adapter.executable,
                thread.cwd,
                ctx.data_root / "run",
                prompt,
                thread_id=claim.thread,
                codex_home=days.adapter.home,
            )
        else:
            days.adapter.queue(claim.thread, prompt)
    except ChamberlainError as error:
        if error.code in (
            ErrorCode.SOURCE_UNAVAILABLE,
            ErrorCode.SOURCE_NOT_CONFIGURED,
            ErrorCode.SOURCE_SIGN_IN_NEEDED,
        ):
            # Both routes use these codes only when prompt delivery could not start.
            with transaction(ctx.db):
                dispatch_repo.queue_did_not_start(ctx.db, claim.token)
        raise
    if private:
        delivered = dispatch_repo.find(ctx.db, claim.token)
        if delivered is None or delivered.state != "started":
            raise ChamberlainError(
                ErrorCode.OPERATION_UNCERTAIN,
                "The private Codex turn ended without starting the scheduled pass. "
                "Check the Codex day chat before continuing.",
            )
        return {"state": "started", "run": run.handle, "route": "private"}
    with transaction(ctx.db):
        dispatch_repo.confirm_queue(ctx.db, claim.token)
    _open_thread(days, claim.thread)
    return {"state": "queued", "run": run.handle}


def _open_thread(days: DayChats, thread: str) -> None:
    """Open the chat once, so Codex Desktop picks up the queued prompt. A miss is not fatal:
    the queue is already confirmed, and a prompt that never starts is reported by the tick."""
    if days.opener is None:
        return
    try:
        days.opener(f"codex://threads/{thread}")
    except (ChamberlainError, OSError):
        log.warning("could not open the Codex chat for a queued pass")


def dispatch(
    ctx: Context,
    days: DayChats,
    action: Literal["automatic", "run_now", "retry"],
    target: str = "",
    *,
    allow_private: bool = False,
) -> dict[str, str] | None:
    if not policy.enabled(ctx):
        if action == "automatic":
            return None
        raise _blocked("Codex automations manage passes in this profile.")
    with transaction(ctx.db):
        _check_available(ctx)
        selected = _select(ctx, action, target)
    if selected is None:
        return None
    schedule, _ = selected
    day = policy.today(ctx, schedule)
    zone = report_zone(ctx)
    chat_day = ctx.clock.now().astimezone(zone).date()
    # A failed probe raises. Only a definite negative before any native queue can switch routes.
    private = not days.adapter.ensure_app()
    if private and (action != "automatic" or not allow_private):
        raise ChamberlainError(
            ErrorCode.SOURCE_UNAVAILABLE,
            "Manual passes require Codex Desktop. Open it and try again. "
            "The scheduled tick can use the private server for an unpaused due pass.",
        )
    thread = days.resolve(ctx, chat_day, zone)
    if thread is None:
        raise ChamberlainError(
            ErrorCode.SOURCE_UNAVAILABLE,
            "Today's Chamberlain chat is missing. Open it in Codex before running a pass.",
        )
    with transaction(ctx.db):
        _check_available(ctx)
        current = _select(ctx, action, target)
        if (
            current != selected
            or day != policy.today(ctx, schedule)
            or chat_day != ctx.clock.now().astimezone(zone).date()
        ):
            raise _blocked("The next pass changed. Reload the schedule.")
        _, run = selected
        if run is None:
            run = policy.get_or_create_run_now(ctx, schedule)
        claimed = policy.reserve(ctx, run, thread.id)
    return _send(ctx, days, run, schedule, claimed, thread, private=private)


def _never_started(ctx: Context) -> ChamberlainError | None:
    """A queued prompt whose window has passed without a turn is a miss the owner should see.

    Looked for before anything expires it: `policy.active_dispatch` ends it silently.
    """
    attempt = dispatch_repo.pending(ctx.db)
    if attempt is None or attempt.state != "queued":
        return None
    run = repo.get_run(ctx.db, attempt.run)
    if run is not None and policy.valid_start(ctx, run, attempt):
        return None
    with transaction(ctx.db):
        dispatch_repo.expire(ctx.db, attempt.token)
    return ChamberlainError(ErrorCode.OPERATION_UNCERTAIN, NEVER_STARTED)


def tick(ctx: Context, days: DayChats | None = None) -> dict[str, str] | None:
    """Called only by the operator's CLI tick, after the run planner."""
    if not policy.enabled(ctx):
        return None
    missed = _never_started(ctx)
    try:
        status = dispatch(
            ctx,
            days or DayChats(checkout_root(), CodexAdapter(), opener=open_link),
            "automatic",
            allow_private=True,
        )
    except ChamberlainError as error:
        dispatch_status.record(ctx, error)
        return {"state": error.code.value, "message": error.message}
    current = dispatch_status.read(ctx)
    kept = current is not None and current.message == NEVER_STARTED
    if missed is not None:
        dispatch_status.record(ctx, missed)
    elif status is not None or not kept:
        dispatch_status.record(ctx, None)
    return status
