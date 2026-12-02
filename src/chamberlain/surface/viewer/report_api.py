"""The report as the viewer's front page, and the owner's own actions on the calendar.

Contract: docs/contracts/06-memory.md (the report section) and 05-grants.md (G-17: every route is
behind the viewer's token and Origin checks). Routes:

- `GET /api/report[?run=<handle>]`: today's report, pass statuses and owner actions, with access
  to previous reports and the important appointments waiting for the owner.
- `POST /api/local-events` and `POST /api/local-events/<id>/remove`: events only the viewer keeps.
- `POST /api/appointments/<action>/acknowledge`: the owner holds the button; the reminder action
  finishes and the audit log names the owner. No tool of the agent reaches these two calls.
"""

import re
from typing import Any

from chamberlain.app.context import Context
from chamberlain.domain.grants import GrantState
from chamberlain.domain.timefmt import ts
from chamberlain.memory import upkeep
from chamberlain.runs import appointments, compose, local_events, report_repo
from chamberlain.runs import repo as runs_repo
from chamberlain.runs.models import RunRow, RunState
from chamberlain.runs.plan import report_zone
from chamberlain.schema.errors import ChamberlainError, ErrorCode
from chamberlain.surface.viewer import schedule_api
from chamberlain.surface.viewer.routes import Request
from chamberlain.surface.viewer.views import pick
from chamberlain.writes import permission_tidy
from chamberlain.writes import repo as writes_repo

EARLIER_LIMIT = 40
RUN_WINDOW = 200
_RUN = re.compile(r"^run_[a-z0-9]{8,32}$")


def appointment_line(item: appointments.ImportantDate) -> dict[str, Any]:
    """One important date: the reminder to acknowledge (`action`) and every reminder time."""
    return {
        **pick(item, "action", "card", "card_title", "title", "start", "due", "next_reminder"),
        "reminders": [{"at": r.reminder_from, "due": r.due} for r in item.reminders],
    }


def due_appointments(ctx: Context) -> list[dict[str, Any]]:
    return [appointment_line(d) for d in appointments.dates(ctx) if d.due]


def _needs_you(ctx: Context) -> list[dict[str, Any]]:
    asks = report_repo.waiting_for_owner(ctx.db, ts(ctx.clock.now()))
    if not asks:
        return []
    held: dict[str, list[dict[str, Any]]] = {}
    for grant in writes_repo.grants_in_states(ctx.db, (GrantState.PROPOSED,)):
        if grant.action is not None:
            held.setdefault(grant.action, []).append(pick(grant, "handle", "title"))
    return [
        pick(ask, "action", "card", "title", "card_title")
        | {"held_replies": held.get(ask.action, [])}
        for ask in asks
    ]


def reported_runs(ctx: Context, runs: list[RunRow]) -> set[str]:
    """The handles of these runs that have a report, from two queries however many runs there are.
    A run that another run's report covers has none of its own."""
    handles = [r.handle for r in runs]
    kept = runs_repo.runs_with_report_handles(ctx.db, handles)
    stored = report_repo.runs_with_stored_report(ctx.db, handles)
    return {
        r.handle
        for r in runs
        if r.report_owner in (None, r.handle)
        and (r.handle in kept or (r.report_owner is None and r.handle in stored))
    }


def report_day(run: RunRow) -> str:
    return run.report_day or run.day


def report_days(runs: list[RunRow], reported: set[str]) -> list[str]:
    return sorted(
        {
            report_day(run)
            for run in runs
            if run.state is RunState.MISSED
            or run.report_owner is not None
            or run.handle in reported
        },
        reverse=True,
    )


def _entry(run: RunRow) -> dict[str, Any]:
    return {
        **pick(run, "schedule", "day", "started_at"),
        "run": run.handle,
        "state": run.state.value,
    }


def reports_for_day(
    ctx: Context, day: str, runs: list[RunRow], reported: set[str]
) -> dict[str, Any]:
    """Day history and factual pass status from the same read used by the front page."""
    kinds = {schedule.name: schedule.kind.value for schedule in runs_repo.schedules(ctx.db)}
    entries: list[dict[str, Any]] = []
    statuses: list[dict[str, Any]] = []
    for run in sorted(runs, key=lambda r: (r.started_at or r.due_at, r.handle)):
        owner = run.report_owner == run.handle
        report = compose.read_composed(ctx, run) if run.handle in reported else None
        entries.append(
            pick(run, "handle", "schedule", "started_at")
            | {"kind": kinds.get(run.schedule, ""), "state": run.state.value, "report": report}
        )
        if run.state is RunState.MISSED:
            statuses.append(_entry(run) | {"due_at": run.due_at, "zone": report_zone(ctx).key})
            continue
        if run.report_owner is None and not ctx.dispatch_passes:
            continue
        if (
            owner
            and run.state is RunState.RUNNING
            and run.started_at
            and (report is None or not report["blocks"])
        ):
            statuses.append(_entry(run) | {"zone": run.report_zone})
        if run.state is RunState.INCOMPLETE and run.finished_at:
            statuses.append(
                _entry(run)
                | {
                    "finished_at": run.finished_at,
                    "zone": run.report_zone,
                    "run_again": schedule_api.retry_state(ctx, run),
                    "write_activity": (
                        writes_repo.has_operation_since(ctx.db, run.started_at, run.session)
                        if run.started_at and run.session
                        else None
                    ),
                }
            )
    return {"day": day, "runs": entries, "passes": statuses}


def front(ctx: Context, chosen: str | None, zone: str) -> dict[str, Any]:
    """Everything the front page draws, but the viewer's own restart line (the app adds it)."""
    if chosen is not None and _RUN.match(chosen) is None:
        raise ChamberlainError(ErrorCode.REQUEST_INVALID, "That is not a run.", field="run")
    runs = runs_repo.recent_runs(ctx.db, RUN_WINDOW)
    reported = reported_runs(ctx, runs)
    with_report = [r for r in runs if r.handle in reported]
    requested = next((r for r in runs if r.handle == chosen), None)
    target = (requested.report_owner or requested.handle) if requested else None
    shown = next((r for r in with_report if r.handle == target), None)
    if chosen is not None and shown is None:
        raise ChamberlainError(ErrorCode.REQUEST_UNKNOWN_HANDLE, "There is no such report.")
    shown = shown or (with_report[0] if with_report else None)
    waiting = [
        _entry(r) for r in runs if r.state in (RunState.DUE, RunState.RUNNING) and r is not shown
    ]
    now = ctx.clock.now()
    today = now.astimezone(report_zone(ctx)).date().isoformat()
    day = report_day(shown) if chosen is not None and shown is not None else today
    daily = reports_for_day(ctx, day, [r for r in runs if report_day(r) == day], reported)
    return {
        **daily,
        "timezone": zone,
        "today": today,
        "report_days": report_days(runs, reported),
        "report": None if shown is None else compose.read_composed(ctx, shown),
        "earlier": [_entry(r) for r in with_report if r is not shown][:EARLIER_LIMIT],
        "waiting": waiting,
        "needs_you": _needs_you(ctx),
        "appointments_due": due_appointments(ctx),
        "permission_tidy": permission_tidy.pending(ctx),
        "upkeep": upkeep.cached_line(ctx),
        "now": ts(now),
    }


def local_event_line(row: Any) -> dict[str, Any]:
    return {
        "id": row.id,
        "title": row.title,
        "location": row.location,
        "all_day": row.all_day,
        "start": row.start_at,
        "end": row.end_at,
    }


def add_local_event(request: Request) -> dict[str, Any]:
    """`POST /api/local-events`: an event only the viewer keeps."""
    return {"event": local_event_line(local_events.add(request.ctx, request.json, request.zone))}


def remove_local_event(request: Request) -> dict[str, Any]:
    """`POST /api/local-events/<id>/remove`."""
    handle = request.match["event"]
    local_events.remove(request.ctx, handle)
    return {"removed": handle}


def acknowledge(request: Request) -> dict[str, Any]:
    """`POST /api/appointments/<action>/acknowledge`: the owner holds the button."""
    handle = request.match["action"]
    appointments.acknowledge(request.ctx, handle)
    return {"acknowledged": handle}
