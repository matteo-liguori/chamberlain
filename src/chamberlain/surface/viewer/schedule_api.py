"""Run now and Run again on the report: the viewer's two ways to start a pass by hand."""

from dataclasses import dataclass
from datetime import datetime, timedelta
from threading import Lock
from typing import Any, Literal

from chamberlain.agents import agent_name
from chamberlain.app.context import Context
from chamberlain.attention.repo import scheduled_pass_in_progress
from chamberlain.runs import dispatch as policy
from chamberlain.runs import dispatch_repo, repo
from chamberlain.runs.models import RunRow, RunState
from chamberlain.schema.errors import ChamberlainError, ErrorCode
from chamberlain.surface.agent import dispatch
from chamberlain.surface.agent.days import DayChats
from chamberlain.surface.viewer.background import Spawn, in_background
from chamberlain.surface.viewer.restart import Activity

_OUTCOME_SHOWN = timedelta(minutes=10)
"""A failed start is shown this long, so an old failure is not shown for the whole day."""
_IN_BACKGROUND = in_background("chamberlain-pass-delivery")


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
        self,
        days: DayChats,
        *,
        spawn: Spawn = _IN_BACKGROUND,
        activity: Activity | None = None,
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
                error = dispatch.deliver(
                    self.days, ctx.data_root, claimed, prompts, check_desktop=True
                )
            except Exception:
                error = ChamberlainError(ErrorCode.OPERATION_UNCERTAIN, "The pass may be queued.")
                raise
            finally:
                with self._lock:
                    delivery.error, delivery.finished = error, True

        self._spawn(self._activity.wrap(work))
        self.settle(ctx)
        return {"pending": True, "run": claimed.run.handle}

    def outcome(self, ctx: Context) -> dict[str, str] | None:
        """Why the last start by hand failed, for a few minutes, so the report can say so."""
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


def run_now_offers(ctx: Context) -> list[str]:
    """The schedules whose pass today is due and not started: the report offers Run now."""
    if not policy.enabled(ctx) or _busy(ctx) is not None:
        return []
    return [s.name for s in repo.schedules(ctx.db) if policy.run_now_allowed(ctx, s)]


def retry_state(ctx: Context, run: RunRow) -> bool:
    """Whether the report offers Run again for this run."""
    return (
        policy.enabled(ctx)
        and run.state is RunState.INCOMPLETE
        and policy.retryable(ctx, policy.schedule_named(ctx, run.schedule), run)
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
    if action == "run_now" and isinstance(name, str):
        return passes.start(ctx, "run_now", name)
    raise ChamberlainError(
        ErrorCode.REQUEST_INVALID, "Choose a run to retry or a schedule to run now."
    )
