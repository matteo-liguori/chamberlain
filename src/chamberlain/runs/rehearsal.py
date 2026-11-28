"""Make one on-demand scheduled pass in an isolated rehearsal store."""

from zoneinfo import ZoneInfo

from chamberlain.app.context import Context
from chamberlain.domain.handles import HandleKind, new_handle
from chamberlain.runs import repo
from chamberlain.runs.models import RunRow, RunState, ScheduleRow
from chamberlain.runs.schedule import REHEARSAL_SCHEDULE, ScheduleSpec, set_schedule
from chamberlain.schema.errors import ChamberlainError, ErrorCode
from chamberlain.store.db import transaction
from chamberlain.store.migrate import stamp


def prepare(ctx: Context, selection: str | None) -> tuple[ScheduleRow, RunRow]:
    """Use the selected pass's kind and profile, and make it due immediately."""
    if not ctx.rehearsal:
        raise ChamberlainError(ErrorCode.REQUEST_INVALID, "Run this against a rehearsal copy.")
    with transaction(ctx.db):
        schedules = repo.schedules(ctx.db)
        if any(s.name == REHEARSAL_SCHEDULE for s in schedules):
            raise ChamberlainError(
                ErrorCode.REQUEST_INVALID,
                "This copy already has a rehearsal pass. View its summary or reset the copy.",
            )
        source = next(
            (s for s in schedules if s.enabled and (selection is None or s.name == selection)), None
        )
        if source is None:
            raise ChamberlainError(
                ErrorCode.REQUEST_INVALID,
                "No enabled scheduled pass matches the selection.",
                fix="Choose an enabled pass from the connection profile.",
            )
        # A pending live wake or session copied in the snapshot must not claim this pass.
        for inherited in repo.runs_in_states(ctx.db, (RunState.DUE, RunState.RUNNING)):
            state = RunState.MISSED if inherited.state is RunState.DUE else RunState.INCOMPLETE
            repo.set_run_state(ctx.db, inherited.handle, state, finished_at=stamp(ctx.clock))
        now = ctx.clock.now()
        local = now.astimezone(ZoneInfo(source.zone))
        set_schedule(
            ctx,
            ScheduleSpec(
                REHEARSAL_SCHEDULE,
                source.kind,
                local.strftime("%H:%M"),
                source.zone,
                enabled=False,
                presync_minutes=0,
            ),
        )
        handle = new_handle(HandleKind.RUN)
        repo.insert_run(
            ctx.db,
            handle=handle,
            schedule=REHEARSAL_SCHEDULE,
            day=local.date().isoformat(),
            state=RunState.DUE,
            due_at=stamp(ctx.clock),
            finished_at=None,
        )
        run = repo.get_run(ctx.db, handle)
        assert run is not None
        return source, run


def latest(ctx: Context) -> RunRow | None:
    return repo.latest_run_for_schedule(ctx.db, REHEARSAL_SCHEDULE)
