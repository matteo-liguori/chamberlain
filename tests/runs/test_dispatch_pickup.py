"""A queued pass opens its chat once, and a pass Codex never starts is reported."""

from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path

from test_dispatch import DAY, LocalCodex, LocalDays

from chamberlain.app.context import Context
from chamberlain.app.wiring import build_app, run_tick
from chamberlain.ports.clock import ManualClock
from chamberlain.runs import dispatch_repo, dispatch_status, repo
from chamberlain.runs.models import PassKind, RunRow, RunState
from chamberlain.runs.schedule import ScheduleSpec, set_schedule
from chamberlain.runs.tuning import MAX_LATE
from chamberlain.surface.agent import dispatch


def test_queued_pass_opens_the_thread_once_and_a_pass_never_started_is_reported(
    tmp_path: Path,
) -> None:
    clock = ManualClock(datetime(2026, 1, 5, 8, 58, tzinfo=UTC))
    codex = LocalCodex()
    days = LocalDays(tmp_path, codex)
    opened: list[str] = []
    days.opener = opened.append
    with closing(build_app(tmp_path, clock=clock, dispatch_passes=True)) as app:
        ctx = app.context
        set_schedule(ctx, ScheduleSpec("morning", PassKind.MAIL, "09:00", "UTC"))
        clock.advance(minutes=3)
        run_tick(app)
        assert dispatch.tick(ctx, days) == {"state": "queued", "run": _run(ctx).handle}
        assert opened == ["codex://threads/1b7a82c0-cbf9-415d-8421-c411b1f45100"]
        assert dispatch.tick(ctx, days) is not None  # still queued: not opened again
        assert len(opened) == 1

        # Codex never starts the turn. Once the window has passed, the owner is told.
        clock.advance(seconds=int(MAX_LATE.total_seconds()) + 60)
        assert dispatch.tick(ctx, days) is None
        problem = dispatch_status.read(ctx)
        assert problem is not None
        assert problem.message == dispatch.NEVER_STARTED
        assert dispatch_repo.pending(ctx.db) is None
        assert dispatch.tick(ctx, days) is None  # a later quiet tick does not hide it
        assert dispatch_status.read(ctx) is not None


def _run(ctx: Context) -> RunRow:
    run = repo.run_for_day(ctx.db, "morning", DAY)
    assert run is not None
    assert run.state is RunState.DUE
    return run
