"""Send each eligible pass to an existing app-owned Desktop conversation."""

import logging
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from chamberlain import codeprint
from chamberlain.agents import DEFAULT_AGENT, AgentId, agent_name
from chamberlain.app.context import Context
from chamberlain.attention.repo import scheduled_pass_in_progress
from chamberlain.dataroot import checkout_root
from chamberlain.domain.timefmt import local_date
from chamberlain.memory import sweeper
from chamberlain.runs import dispatch as policy
from chamberlain.runs import dispatch_repo, dispatch_status, repo, stages, staging
from chamberlain.runs.dispatch_repo import Dispatch
from chamberlain.runs.models import RunRow, RunState, ScheduleRow
from chamberlain.runs.plan import report_zone
from chamberlain.runs.schedule import chat_title, pass_opening
from chamberlain.runs.tuning import MAIL_BATCH
from chamberlain.schema.errors import ChamberlainError, ErrorCode
from chamberlain.schema.safelog import log_failure
from chamberlain.store.db import DB_NAME, connect, transaction
from chamberlain.surface.agent import app_server, claude_days
from chamberlain.surface.agent.claude import ClaudeRunner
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


def _day_chat(ctx: Context) -> str:
    return f"{agent_name(ctx.agent)} day chat"


def may_be_queued(ctx: Context) -> str:
    """The start of what the owner or agent reads while a pass's delivery is uncertain."""
    return f"A pass may already be queued. Check the {_day_chat(ctx)}"


def require_enabled(ctx: Context) -> None:
    if not policy.enabled(ctx):
        raise _blocked("Codex automations manage passes in this profile.")


def _check_available(ctx: Context) -> None:
    if pending := policy.active_dispatch(ctx):
        if pending.state == "uncertain":
            raise ChamberlainError(
                ErrorCode.OPERATION_UNCERTAIN,
                f"{may_be_queued(ctx)} before continuing.",
            )
        raise _blocked(f"A pass is already queued in the {_day_chat(ctx)}.")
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
        raise _blocked(
            f"This pass cannot be repeated safely. Check its activity in {agent_name(ctx.agent)}."
        )
    return schedule, run


Route = Literal["claude", "private", "desktop"]
"""How a pass reaches its agent: Claude turns in the day's session, private Codex turns on the
app server, or prompts queued in the Codex Desktop chat."""


@dataclass(frozen=True)
class Claimed:
    """A reserved pass, resolved on the serving thread so that delivery touches no database."""

    run: RunRow
    schedule: ScheduleRow
    claim: Dispatch
    thread: Thread
    route: Route
    plan: stages.Plan
    agent: AgentId = DEFAULT_AGENT


@dataclass(frozen=True)
class Quiet:
    """A pass that found nothing to do, recorded as finished without any turn."""

    run: RunRow


def _prompts(claimed: Claimed) -> list[str]:
    """Every prompt of the pass, in the order they are queued: the first starts the pass and the
    others (a large pass) carry the later stages."""
    run, schedule, token = claimed.run, claimed.schedule, claimed.claim.token
    opening = pass_opening(
        schedule.name,
        schedule.kind.value,
        schedule.zone,
        day=run.day,
        dispatch_token=token,
        agent=claimed.agent,
    )
    return stages.prompts(opening, claimed.plan, token, MAIL_BATCH)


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


def queue_all(adapter: CodexAdapter, thread: str, prompts: list[str]) -> ChamberlainError | None:
    """Queue every prompt of a pass in order; Codex runs them one after another once the chat is
    opened. Only a failure of the first leaves the pass unqueued. A later one is logged and the
    pass goes on without it: the first prompt already carries the start code, and what the missing
    stage would have done is picked up by the report stage or the next pass."""
    for index, prompt in enumerate(prompts):
        try:
            adapter.queue(thread, prompt)
        except ChamberlainError as error:
            if index == 0:
                return error
            log.warning("a later stage of a queued pass could not be queued")
            break
    return None


def deliver(
    days: DayChats, data_root: Path, claimed: Claimed, prompts: list[str], *, check_desktop: bool
) -> ChamberlainError | None:
    """Every prompt of a claimed pass, by its route. Touches no database connection of the
    caller's, so a manual pass runs it in a worker: `finish_queue` applies the result.

    `check_desktop` is for a manual pass, whose claim does not wait for Codex Desktop to start;
    the tick's claim has already probed it to choose between the Desktop and private routes."""
    thread = claimed.thread.id
    try:
        match claimed.route:
            case "claude":
                days.claude.require_login()
                _run_claude(days.claude, data_root, claimed, prompts)
            case "private":
                days.adapter.require_login()
                _run_private(days.adapter, data_root, claimed, prompts)
            case "desktop":
                if check_desktop and not days.adapter.ensure_app():
                    raise ChamberlainError(ErrorCode.SOURCE_UNAVAILABLE, NEEDS_DESKTOP)
                if (error := queue_all(days.adapter, thread, prompts)) is not None:
                    return error
                open_thread(days, thread)
    except ChamberlainError as error:
        return error
    return None


def _send(ctx: Context, days: DayChats, claimed: Claimed) -> dict[str, str]:
    """The tick's delivery, settled at once on its own connection."""
    error = deliver(days, ctx.data_root, claimed, _prompts(claimed), check_desktop=False)
    finish_queue(ctx, claimed.claim.token, error)
    if claimed.route != "desktop":
        _tidy_after_pass(ctx)
    if error is not None:
        raise error
    if claimed.route == "desktop":
        return {"state": "queued", "run": claimed.run.handle}
    return {"state": "started", "run": claimed.run.handle, "route": claimed.route}


def _tidy_after_pass(ctx: Context) -> None:
    """The private turns have ended: move what the agent left loose to quarantine now, so its
    next reply tells it (M-26). A queued Desktop pass is tidied by the next tick's sweep."""
    if codeprint.out_of_date():  # old code must not run maintenance by new rules (A-40)
        return
    try:
        sweeper.scan_orphans(ctx, ctx.clock.now())
    except Exception:
        log_failure(log, "the orphan scan after a pass failed")


def _run_private(
    adapter: CodexAdapter, data_root: Path, claimed: Claimed, prompts: list[str]
) -> None:
    """The private route with Codex: one app-server turn per stage in the day's chat."""

    def turn(prompt: str) -> None:
        app_server.run_remote(
            adapter.executable,
            claimed.thread.cwd,
            data_root / "run",
            prompt,
            thread_id=claimed.thread.id,
            codex_home=adapter.home,
        )

    _stages(prompts, turn, data_root, claimed.claim.token, "Codex")


def _stages(
    prompts: list[str], turn: Callable[[str], None], data_root: Path, token: str, agent: str
) -> None:
    """One private turn per stage, in order. The first must start the pass; a later turn that
    fails is logged and the next one still runs, so the report stage is attempted."""
    turn(prompts[0])
    if not _pass_started(data_root, token):
        raise ChamberlainError(
            ErrorCode.OPERATION_UNCERTAIN,
            f"The private {agent} turn ended without starting the scheduled pass. "
            f"Check the {agent} day chat before continuing.",
        )
    for prompt in prompts[1:]:
        try:
            turn(prompt)
        except ChamberlainError:
            log.warning("a later stage of a private pass did not finish")


def _pass_started(data_root: Path, token: str) -> bool:
    """Whether this pass's claim is `started`, read on a connection of its own: a manual pass
    runs in a worker, which must not use the serving thread's connection, and the agent's own
    tool server records the start from another process."""
    db = connect(data_root / DB_NAME, must_exist=True)
    try:
        attempt = dispatch_repo.find(db, token)
    finally:
        db.close()
    return attempt is not None and attempt.state == "started"


def _run_claude(
    runner: ClaudeRunner, data_root: Path, claimed: Claimed, prompts: list[str]
) -> None:
    """The private route with Claude: the day's session, one `--resume` turn per stage. The
    session is created by its first turn (a transcript is how it is known to exist)."""
    session = claimed.thread.id
    name = chat_title(claimed.run.day)
    first = not runner.has_session(session)

    def turn(prompt: str) -> None:
        nonlocal first
        runner.run_turn(data_root, session, prompt, first=first, name=name if first else None)
        first = False

    _stages(prompts, turn, data_root, claimed.claim.token, "Claude")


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
) -> Claimed | Quiet | None:
    """Everything that needs the database, in order. `probe` says whether a Codex pass takes
    the private route rather than the Desktop queue.
    Today's chat is started when there is none, for the tick and manual passes alike. A failed
    creation raises before `policy.reserve`, so no claim is left behind.

    A scheduled pass with nothing to do is settled here, before Codex is asked for anything: the
    owner's own Run now and Run again always run. The pass's stages are decided at the claim."""
    with transaction(ctx.db):
        _check_available(ctx)
        selected = _select(ctx, action, target)
        if (
            selected is not None
            and action == "automatic"
            and selected[1] is not None
            and staging.nothing_new(ctx)
        ):
            staging.record_nothing_new(ctx, selected[1])
            return Quiet(selected[1])
    if selected is None:
        return None
    schedule, _ = selected
    day = policy.today(ctx, schedule)
    zone = report_zone(ctx)
    chat_day = local_date(ctx.clock.now(), zone)
    thread: Thread | None = None
    route: Route = "claude"
    if ctx.agent == "codex":
        route = "private" if probe() else "desktop"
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
            or chat_day != local_date(ctx.clock.now(), zone)
        ):
            raise _blocked("The next pass changed. Reload the schedule.")
        _, run = selected
        if run is None:
            run = policy.get_or_create_run_now(ctx, schedule)
        plan = staging.plan_for(ctx)
        if thread is None:
            # Claude: the day's session is minted with the claim, no chat has to exist beforehand.
            thread = claude_days.as_thread(
                ctx, claude_days.session_for(ctx, chat_day), ctx.clock.now()
            )
        claimed = policy.reserve(ctx, run, thread.id, plan.dumps())
    return Claimed(run, schedule, claimed, thread, route, plan, ctx.agent)


def dispatch(
    ctx: Context,
    days: DayChats,
    action: Literal["automatic", "run_now", "retry"],
    target: str = "",
    *,
    allow_private: bool = False,
) -> dict[str, str] | None:
    if action == "automatic" and not policy.enabled(ctx):
        return None
    require_enabled(ctx)

    def probe() -> bool:
        # A failed probe raises. Only a definite negative before any native queue can switch routes.
        private = not days.adapter.ensure_app()
        if private and (action != "automatic" or not allow_private):
            raise ChamberlainError(ErrorCode.SOURCE_UNAVAILABLE, NEEDS_DESKTOP)
        return private

    claimed = _claim(ctx, days, action, target, probe)
    if claimed is None:
        return None
    if isinstance(claimed, Quiet):
        return {"state": "quiet", "run": claimed.run.handle}
    return _send(ctx, days, claimed)


def claim_manual(
    ctx: Context, days: DayChats, action: Literal["run_now", "retry"], target: str
) -> tuple[Claimed, list[str]]:
    """A manual pass, claimed without touching Codex: a Codex pass takes the Desktop route.
    Hand the prompts to `deliver` (with `check_desktop`) in a worker."""
    require_enabled(ctx)
    claimed = _claim(ctx, days, action, target, lambda: False)
    assert isinstance(claimed, Claimed)
    return claimed, _prompts(claimed)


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
