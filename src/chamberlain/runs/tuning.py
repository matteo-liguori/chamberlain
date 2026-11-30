"""Numbers of the runs track (the lifetime lines live in docs/contracts/06-memory.md)."""

from datetime import date, datetime, timedelta
from typing import Final

MAX_LATE: Final = timedelta(hours=6)
"""A pass first noticed this long after its time is recorded as missed, not run late. This is
the outer limit for a pass that waits."""
MIN_PASS_GAP: Final = timedelta(hours=2)
"""A waiting pass is folded in (marked `missed`, never dispatched, never reported) when another
pass of the same schedule-local day started less than this before its due time or before now.
Each pass picks up the mail where the last stopped, so the earlier pass covered it. Of several
passes waiting on one day only the newest is dispatched. An overdue pass otherwise runs as soon
as it can. The first pass of a day is never folded into the previous day's. One place for this."""
RUN_KEEP: Final = timedelta(days=35)
"""A run row is deleted this long after its day; reports have their own `expires_at`."""
REPORT_HOURS: Final = 14 * 24
"""Lifetime of a report the harness itself stores."""
NOTE_OPEN: Final = timedelta(days=7)
NOTE_KEEP: Final = timedelta(days=14)
NOTE_MAX_CHARS: Final = 150
UPDATE_CHECK_EVERY: Final = timedelta(hours=24)
UPDATE_RETRY_AFTER: Final = timedelta(hours=1)
TAG_PREFIX: Final = "chamberlain/v"
WEEKDAYS_ALL: Final = "1,2,3,4,5,6,7"
SYNC_PRESYNC_MINUTES: Final = 5
"""Default lead of the mail folder sync before a scheduled pass (07-attention.md A-26)."""
PRESYNC_MAX_MINUTES: Final = 120
VIEWER_ACTOR: Final = "human:viewer"
"""The audit actor of every change the person makes in the viewer."""


def earliest_retained_run_day(now: datetime) -> date:
    """The oldest run day still kept by the records sweeper."""
    return (now - RUN_KEEP).date()
