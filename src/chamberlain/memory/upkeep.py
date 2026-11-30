"""The upkeep numbers: how fresh the cards are and how many upcoming events lack a category.

Contract: docs/contracts/06-memory.md (Upkeep rotation). One function for the report and the
viewer. The card figures are store reads; the event count reads the calendars (bounded pages).
"""

from dataclasses import dataclass
from datetime import datetime, timedelta

from chamberlain.app.context import Context
from chamberlain.domain.timefmt import parse
from chamberlain.memory import labels, rotation


@dataclass(frozen=True)
class Upkeep:
    open_cards: int
    stale_cards: int
    """Open cards not checked for `STALE_CHECK_DAYS` (7) or more."""
    oldest_check_age: timedelta | None
    """How long ago the least recently checked open card was checked; None with no open cards."""
    unlabelled_events: int
    """Events in the next `LABEL_WINDOW_DAYS` (7) with no category, each counted once."""
    labels_complete: bool
    """False when a calendar could not be read in full, so `unlabelled_events` may be low."""


def upkeep(ctx: Context) -> Upkeep:
    now: datetime = ctx.clock.now()
    stale, oldest = rotation.stale_cards(ctx.db, now)
    found = labels.unlabelled_events(ctx)
    return Upkeep(
        open_cards=rotation.open_count(ctx.db),
        stale_cards=stale,
        oldest_check_age=None if oldest is None else now - parse(oldest),
        unlabelled_events=found.total,
        labels_complete=found.complete,
    )
