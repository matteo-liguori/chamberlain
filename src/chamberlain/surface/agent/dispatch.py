"""Send each eligible pass to an existing app-owned Desktop conversation."""

import logging
from collections.abc import Callable
from dataclasses import dataclass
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
NEEDS_DESKTOP = (
    "Manual passes require Codex Desktop. Open it and try again. "
    "The scheduled tick can use the private server for an unpaused due pass."
)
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


@dataclass(frozen=True)
class Claimed:
    """A reserved pass, resolved on the serving thread so that delivery touches no database."""

    run: RunRow
    schedule: ScheduleRow
    claim: Dispatch
    thread: Thread
    private: bool


def _prompt(ctx: Context, claimed: Claimed) -> str:
    run, schedule = claimed.run, claimed.schedule
    late = ctx.clock.now().replace(second=0, microsecond=0) > parse(run.due_at)
    return pass_prompt(
        schedule.name,
        schedule.kind.value,
        schedule.zone,
        day=run.day,
        dispatch_token=claimed.claim.token,
        late=late,
    )


def finish_queue(ctx: Context, token: str, error: ChamberlainError | None) -> None:
    """Apply a native queue's outcome. Any other error leaves the claim uncertain."""
    if error is None:
        with transaction(ctx.db):
            dispatch_repo.confirm_queue(ctx.db, token)
    elif error.code in (
        ErrorCode.SOURCE_UNAVAILABLE,
        ErrorCode.SOURCE_NOT_CONFIGURED,
        ErrorCode.SOURCE_SIGN_IN_NEEDED,
    ):
        # Both routes use these codes only when prompt delivery could not start.
        with transaction(ctx.db):
            dispatch_repo.queue_did_not_start(ctx.db, token)


def _send(ctx: Context, days: DayChats, claimed: Claimed) -> dict[str, str]:
    run, claim = claimed.run, claimed.claim
    prompt = _prompt(ctx, claimed)
    try:
        if claimed.private:
            days.adapter.require_login()
            app_server.run_remote(
                days.adapter.executable,
                claimed.thread.cwd,
                ctx.data_root / "run",
                prompt,
                thread_id=claim.thread,
                codex_home=days.adapter.home,
            )
        else:
            days.adapter.queue(claim.thread, prompt)
    except ChamberlainError as error:
        finish_queue(ctx, claim.token, error)
        raise
    if claimed.private:
        delivered = dispatch_repo.find(ctx.db, claim.token)
        if delivered is None or delivered.state != "started":
            raise ChamberlainError(
                ErrorCode.OPERATION_UNCERTAIN,
                "The private Codex turn ended without starting the scheduled pass. "
                "Check the Codex day chat before continuing.",
            )
        return {"state": "started", "run": run.handle, "route": "private"}
    finish_queue(ctx, claim.token, None)
    open_thread(days, claim.thread)
    return {"state": "queued", "run": run.handle}


def open_thread(days: DayChats, thread: str) -> None:
    """Open the chat once, so Codex Desktop picks up the queued prompt. A miss is not fatal:
    the queue is already confirmed, and a prompt that never starts is reported by the tick."""
    if days.opener is None:
        return
    try:
        days.opener(f"codex://threads/{thread}")
    except (ChamberlainError, OSError):
        log.warning("could not open the Codex chat for a queued pass")


def _claim(
    ctx: Context,
    days: DayChats,
    action: Literal["automatic", "run_now", "retry"],
    target: str,
    probe: Callable[[], bool],
) -> Claimed | None:
    """Everything that needs the database, in order. `probe` says whether the route is private.
    Today's chat is started when there is none, for the tick and manual passes alike. A failed
    creation raises before `policy.reserve`, so no claim is left behind."""
    with transaction(ctx.db):
        _check_available(ctx)
        selected = _select(ctx, action, target)
    if selected is None:
        return None
    schedule, _ = selected
    day = policy.today(ctx, schedule)
    zone = report_zone(ctx)
    chat_day = ctx.clock.now().astimezone(zone).date()
    private = probe()
    thread = days.resolve(ctx, chat_day, zone)
    if thread is None:
        # Dispatch mode only (`policy.enabled`). Creation runs here, on the caller's thread:
        # the claim needs the chat's ID, and this happens once a day, on the first scheduled
        # pass or an owner's Run now or Retry click, which may wait for the chat to start.
        days.ensure(chat_day, zone)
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
    return Claimed(run, schedule, claimed, thread, private)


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

    def probe() -> bool:
        # A failed probe raises. Only a definite negative before any native queue can switch routes.
        private = not days.adapter.ensure_app()
        if private and (action != "automatic" or not allow_private):
            raise ChamberlainError(ErrorCode.SOURCE_UNAVAILABLE, NEEDS_DESKTOP)
        return private

    claimed = _claim(ctx, days, action, target, probe)
    return None if claimed is None else _send(ctx, days, claimed)


def claim_manual(
    ctx: Context, days: DayChats, action: Literal["run_now", "retry"], target: str
) -> tuple[Claimed, str]:
    """A manual pass, claimed without touching Codex. Hand the prompt to `deliver` in a worker."""
    if not policy.enabled(ctx):
        raise _blocked("Codex automations manage passes in this profile.")
    claimed = _claim(ctx, days, action, target, lambda: False)
    assert claimed is not None
    return claimed, _prompt(ctx, claimed)


def deliver(days: DayChats, thread: str, prompt: str) -> ChamberlainError | None:
    """The Codex half of a manual pass. Touches no database: `finish_queue` applies the result."""
    try:
        if not days.adapter.ensure_app():
            raise ChamberlainError(ErrorCode.SOURCE_UNAVAILABLE, NEEDS_DESKTOP)
        days.adapter.queue(thread, prompt)
    except ChamberlainError as error:
        return error
    open_thread(days, thread)
    return None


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
