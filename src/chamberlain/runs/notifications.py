"""Find recent finished passes that left a new owner ask still waiting."""

from collections.abc import Callable

from chamberlain.app.context import Context
from chamberlain.domain.timefmt import minus, ts
from chamberlain.runs import repo

_LOOKBACK_HOURS = 24
CountStandaloneAsks = Callable[[Context, str, str, str], int]


def pending_owner_passes(ctx: Context, *, standalone_asks: CountStandaloneAsks) -> dict[str, int]:
    """Recent finished passes with a new ask still waiting in the viewer."""
    now = ctx.clock.now()
    current = ts(now)
    passes = repo.completed_owner_passes(ctx.db, minus(now, hours=_LOOKBACK_HOURS), current)
    result: dict[str, int] = {}
    for run in passes:
        count = repo.new_open_owner_action_count(ctx.db, run.handle, current)
        count += standalone_asks(ctx, run.session, run.started_at, run.finished_at)
        if count:
            result[run.handle] = count
    return result
