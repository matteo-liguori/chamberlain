"""Lifetime rules of the runs track's own tables, run inside the sweeper's records step.

Reports are artifacts and
follow memory's rules; only the rows that name them are trimmed here.
"""

from datetime import datetime

from chamberlain.app.context import Context
from chamberlain.runs import local_events, repo
from chamberlain.runs.tuning import earliest_retained_run_day
from chamberlain.store.db import transaction


def trim_runs(ctx: Context, now: datetime) -> int:
    """Delete run rows 35 days past their day."""
    edge = earliest_retained_run_day(now).isoformat()
    with transaction(ctx.db):
        return repo.delete_runs_before(ctx.db, edge)


COMPACTORS = [
    ("runs_trimmed", trim_runs),
    ("local_events_trimmed", local_events.trim),
]
"""Added to `app.wiring.COMPACTORS`."""
