"""The authenticated viewer's local schedule controls."""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from threading import Lock
from threading import Thread as Worker
from typing import Any, Literal
from urllib.parse import urlencode

from chamberlain.agents import agent_name
from chamberlain.app.context import Context
from chamberlain.attention.repo import scheduled_pass_in_progress
from chamberlain.runs import dispatch as policy
from chamberlain.runs import dispatch_repo, dispatch_status, repo
from chamberlain.runs.models import RunRow, RunState, ScheduleRow
from chamberlain.runs.plan import report_zone
from chamberlain.runs.tuning import VIEWER_ACTOR
from chamberlain.schema.errors import ChamberlainError, ErrorCode
from chamberlain.store.db import transaction
from chamberlain.surface.agent import dispatch, rollout
from chamberlain.surface.agent.days import DayChats, manual_marker
from chamberlain.surface.viewer.restart import Activity

STARTING = "Starting the pass..."
_OUTCOME_SHOWN = timedelta(minutes=10)
"""A failed start is shown this long, so an old failure is not shown for the whole day."""

Spawn = Callable[[Callable[[], None]], None]


def _in_background(work: Callable[[], None]) -> None:
    Worker(target=work, name="chamberlain-pass-delivery", daemon=True).start()


@dataclass
class _Delivery:
    token: str
    finished: bool = False
    error: ChamberlainError | None = None


class ManualPasses:
    """Run now and Retry. Starting Codex Desktop and queueing take up to a minute, so they run
    in a background worker while the viewer's single thread serves on. The worker touches no
    database connection: the claim is reserved first, and the worker's outcome is applied to it
    on the serving thread by `settle`, at the next read or request."""

    def __init__(
        self, days: DayChats, *, spawn: Spawn = _in_background, activity: Activity | None = None
    ) -> None:
        self.days = days
        self._activity = activity or Activity()
        self._spawn = spawn
        self._lock = Lock()
        self._deliveries: list[_Delivery] = []
        self._outcome: tuple[datetime, ChamberlainError] | None = None

    def start(
        self, ctx: Context, action: Literal["run_now", "retry"], target: str
    ) -> dict[str, Any]:
        self.settle(ctx)
        claimed, prompts = dispatch.claim_manual(ctx, self.days, action, target)
        delivery = _Delivery(claimed.claim.token)
        with self._lock:
            self._deliveries.append(delivery)
            self._outcome = None

        def work() -> None:
            error = None
            try:
                if claimed.agent == "claude":
                    error = dispatch.deliver_claude(
                        self.days.claude, ctx.data_root, claimed, prompts
                    )
                else:
                    error = dispatch.deliver(self.days, claimed.thread.id, prompts)
            except Exception:
                error = ChamberlainError(ErrorCode.OPERATION_UNCERTAIN, "The pass may be queued.")
                raise
            finally:
                with self._lock:
                    delivery.error, delivery.finished = error, True

        self._spawn(self._activity.wrap(work))
        self.settle(ctx)
        return {"pending": True, "run": claimed.run.handle}

    def starting(self) -> bool:
        with self._lock:
            return bool(self._deliveries)

    def outcome(self, ctx: Context) -> dict[str, str] | None:
        with self._lock:
            shown = self._outcome
        if shown is None or ctx.clock.now() - shown[0] > _OUTCOME_SHOWN:
            return None
        return {"code": shown[1].code.value, "message": shown[1].message}

    def settle(self, ctx: Context) -> None:
        """Apply finished deliveries to their claims (serving thread only)."""
        with self._lock:
            done = [d for d in self._deliveries if d.finished]
            self._deliveries = [d for d in self._deliveries if not d.finished]
        for delivery in done:
            dispatch.finish_queue(ctx, delivery.token, delivery.error)
            if delivery.error is not None:
                with self._lock:
                    self._outcome = (ctx.clock.now(), delivery.error)


def _busy(ctx: Context) -> str | None:
    attempt = dispatch_repo.pending(ctx.db)
    if attempt is not None:
        run = repo.get_run(ctx.db, attempt.run)
        if run is not None and policy.valid_start(ctx, run, attempt):
            if attempt.state == "uncertain":
                name = agent_name(ctx.agent)
                return f"A pass may already be queued. Check the {name} day chat."
            return f"A scheduled pass is queued in {agent_name(ctx.agent)}."
    if scheduled_pass_in_progress(ctx.db):
        return "A scheduled pass is running."
    return None


def state(
    ctx: Context, days: DayChats | None = None, passes: ManualPasses | None = None
) -> dict[str, Any]:
    if not policy.enabled(ctx):
        return {"enabled": False}
    if passes is not None:
        passes.settle(ctx)
    starting = passes is not None and passes.starting()
    busy = STARTING if starting else _busy(ctx)
    link = None
    native_chat = None
    model = None
    notice = None
    if days is not None and days.checkout is not None and ctx.agent != "claude":
        zone = report_zone(ctx)
        day = ctx.clock.now().astimezone(zone).date()
        try:
            thread = days.resolve(ctx, day, zone)
        except ChamberlainError as error:
            # The Schedule page must draw even when the day's chat cannot be found.
            thread, notice = None, error.message
        notice = notice or days.notice(day)
        if thread is not None:
            native_chat = f"codex://threads/{thread.id}"
            model = rollout.latest_turn_model(thread.path)
        elif busy is None:
            query = urlencode({"path": str(days.checkout), "prompt": manual_marker(day)})
            link = f"codex://threads/new?{query}"
    problem = dispatch_status.read(ctx)
    return {
        "enabled": True,
        "agent": ctx.agent,
        "busy": busy,
        "new_chat": link,
        "native_chat": native_chat,
        "last_model": model,
        "notice": notice,
        "starting": starting,
        "outcome": passes.outcome(ctx) if passes is not None else None,
        "problem": problem.model_dump(mode="json") if problem else None,
    }


def schedule_state(ctx: Context, schedule: ScheduleRow, busy: bool) -> dict[str, bool]:
    return {
        "paused": policy.enabled(ctx) and schedule.paused,
        "run_now": not busy and policy.run_now_allowed(ctx, schedule),
    }


def retry_state(
    ctx: Context, run: RunRow, *, busy: bool = False, schedule: ScheduleRow | None = None
) -> bool:
    """Whether Run again is offered. `schedule` is the run's, when the caller already holds it."""
    return (
        policy.enabled(ctx)
        and not busy
        and run.state is RunState.INCOMPLETE
        and policy.retryable(ctx, schedule or policy.schedule_named(ctx, run.schedule), run)
        and _busy(ctx) is None
    )


def control(ctx: Context, body: dict[str, Any], passes: ManualPasses) -> dict[str, Any]:
    if not policy.enabled(ctx):
        raise ChamberlainError(
            ErrorCode.OPERATION_ALREADY_SETTLED, "Codex automations manage passes in this profile."
        )
    action = body.get("action")
    if action == "retry" and isinstance(run := body.get("run"), str):
        return passes.start(ctx, "retry", run)
    name = body.get("schedule")
    if isinstance(name, str):
        if action == "run_now":
            return passes.start(ctx, "run_now", name)
        if action in ("pause", "resume"):
            paused = action == "pause"
            with transaction(ctx.db):
                schedule = policy.schedule_named(ctx, name)
                if schedule.paused != paused:
                    repo.pause_schedule(ctx.db, name, paused=paused)
                    ctx.services.audit.append(
                        actor=VIEWER_ACTOR,
                        kind="schedule.paused" if paused else "schedule.resumed",
                        subject=None,
                        summary=f"{name} was {'paused' if paused else 'resumed'}.",
                    )
            return {"schedule": name, "paused": paused}
    raise ChamberlainError(ErrorCode.REQUEST_INVALID, "Choose a schedule or run and its action.")
