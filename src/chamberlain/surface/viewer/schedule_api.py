"""The authenticated viewer's local schedule controls."""

from typing import Any
from urllib.parse import urlencode

from chamberlain.app.context import Context
from chamberlain.attention.repo import scheduled_pass_in_progress
from chamberlain.runs import dispatch as policy
from chamberlain.runs import dispatch_repo, dispatch_status, repo
from chamberlain.runs.models import RunRow, ScheduleRow
from chamberlain.runs.plan import report_zone
from chamberlain.runs.tuning import VIEWER_ACTOR
from chamberlain.schema.errors import ChamberlainError, ErrorCode
from chamberlain.store.db import transaction
from chamberlain.surface.agent import dispatch, rollout
from chamberlain.surface.agent.days import DayChats, manual_marker


def _busy(ctx: Context) -> str | None:
    attempt = dispatch_repo.pending(ctx.db)
    if attempt is not None:
        run = repo.get_run(ctx.db, attempt.run)
        if run is not None and policy.valid_start(ctx, run, attempt):
            if attempt.state == "uncertain":
                return "A pass may already be queued. Check the Codex day chat."
            return "A scheduled pass is queued in Codex."
    if scheduled_pass_in_progress(ctx.db):
        return "A scheduled pass is running."
    return None


def state(ctx: Context, days: DayChats | None = None) -> dict[str, Any]:
    if not policy.enabled(ctx):
        return {"enabled": False}
    busy = _busy(ctx)
    link = None
    native_chat = None
    model = None
    notice = None
    if days is not None and days.checkout is not None:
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
        "busy": busy,
        "new_chat": link,
        "native_chat": native_chat,
        "last_model": model,
        "notice": notice,
        "problem": problem.model_dump(mode="json") if problem else None,
    }


def schedule_state(ctx: Context, schedule: ScheduleRow, busy: bool) -> dict[str, bool]:
    return {
        "paused": policy.enabled(ctx) and schedule.paused,
        "run_now": not busy and policy.run_now_allowed(ctx, schedule),
    }


def retry_state(ctx: Context, run: RunRow, *, busy: bool = False) -> bool:
    return (
        policy.enabled(ctx)
        and not busy
        and policy.retryable(ctx, policy.schedule_named(ctx, run.schedule), run)
        and _busy(ctx) is None
    )


def control(ctx: Context, body: dict[str, Any], days: DayChats) -> dict[str, Any]:
    if not policy.enabled(ctx):
        raise ChamberlainError(
            ErrorCode.OPERATION_ALREADY_SETTLED, "Codex automations manage passes in this profile."
        )
    action = body.get("action")
    if action == "retry" and isinstance(run := body.get("run"), str):
        return dispatch.dispatch(ctx, days, "retry", run) or {}
    name = body.get("schedule")
    if isinstance(name, str):
        if action == "run_now":
            return dispatch.dispatch(ctx, days, "run_now", name) or {}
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
