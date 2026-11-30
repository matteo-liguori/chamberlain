"""The upkeep numbers: how fresh the cards are and how many upcoming events lack a category.

Contract: docs/contracts/06-memory.md (Upkeep rotation). One function for the report and the
viewer. The card figures are store reads; the event count reads the calendars (bounded pages).
"""

import json
import logging
from dataclasses import dataclass
from datetime import datetime, timedelta

from chamberlain.app.context import Context
from chamberlain.attention.tuning import STALE_CHECK_DAYS
from chamberlain.domain.timefmt import parse
from chamberlain.memory import labels, rotation
from chamberlain.schema.safelog import log_failure
from chamberlain.store.db import transaction
from chamberlain.store.migrate import stamp
from chamberlain.store.schema import get_state, set_state

log = logging.getLogger("chamberlain.memory")

UPKEEP_KEY = "memory.upkeep_line"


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


def describe(found: Upkeep) -> str:
    """One short line: `Upkeep: 26 open cards · 4 not checked in 7+ days · all events this week
    have a category`. A calendar not read in full says so rather than give a low count."""
    cards = f"{found.open_cards} open card{'' if found.open_cards == 1 else 's'}"
    stale = (
        f"{found.stale_cards} not checked in {STALE_CHECK_DAYS}+ days"
        if found.stale_cards
        else f"all checked in the last {STALE_CHECK_DAYS} days"
    )
    if not found.labels_complete:
        events = "events this week not read in full, so not counted"
    elif found.unlabelled_events:
        many = found.unlabelled_events != 1
        events = (
            f"{found.unlabelled_events} event{'s' if many else ''} this week without a category"
        )
    else:
        events = "all events this week have a category"
    return f"Upkeep: {cards} · {stale} · {events}"


def record_line(ctx: Context) -> str | None:
    """Work out the line now (this reads the calendars) and keep it for the viewer, which never
    reads calendars to draw the front page. None when it could not be worked out."""
    try:
        line = describe(upkeep(ctx))
        with transaction(ctx.db):
            set_state(
                ctx.db, ctx.clock, UPKEEP_KEY, json.dumps({"line": line, "at": stamp(ctx.clock)})
            )
        return line
    except Exception:
        log_failure(log, "working out the upkeep line failed")
        return None


def cached_line(ctx: Context) -> dict[str, str] | None:
    """The last line recorded at report time and when, for the viewer."""
    raw = get_state(ctx.db, UPKEEP_KEY)
    if raw is None:
        return None
    try:
        found = json.loads(raw)
        return {"line": str(found["line"]), "at": str(found["at"])}
    except (ValueError, KeyError, TypeError):
        return None
