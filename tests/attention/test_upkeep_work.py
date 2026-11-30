# pyright: reportAttributeAccessIssue=false, reportOptionalMemberAccess=false
"""Upkeep work raised when a scheduled pass starts: the card rotation and the labels to give.

Contract: docs/contracts/07-attention.md (card.rotation_due, calendar.label_needed).
"""

from dataclasses import replace
from datetime import datetime, timedelta
from typing import Any

import pytest

from chamberlain.app.context import Context, SourceRouter
from chamberlain.app.core import App
from chamberlain.attention import repo, tick
from chamberlain.attention.handlers import HANDLERS, HOOKS
from chamberlain.connectors.fake import FakeProvider
from chamberlain.domain.calendar import EventFields
from chamberlain.memory.handlers import HANDLERS as MEMORY_HANDLERS
from chamberlain.ports.clock import ManualClock
from chamberlain.runs.models import PassKind
from chamberlain.runs.schedule import ScheduleSpec, set_schedule

SCHEDULED = {"agent": "daily", "purpose": "scheduled"}


@pytest.fixture
def both(ctx: Context, seed: Any) -> App:
    return App(ctx, {**HANDLERS, **MEMORY_HANDLERS}, HOOKS)


def _kinds(reply: Any, kind: str) -> list[str]:
    return [w.subject for w in reply.data.work if w.kind.value == kind]


def test_a_scheduled_pass_is_offered_the_oldest_checked_cards_and_an_interactive_start_is_not(
    both: App, ctx: Context, seed: Any, clock: ManualClock
) -> None:
    for name in ("a", "b", "c"):
        set_schedule(ctx, ScheduleSpec(name, PassKind.MAIL, "07:00", "UTC"))
    cards = [seed.card(f"Card {i}") for i in range(5)]
    for age, card in enumerate(reversed(cards)):  # the first one made is the oldest checked
        seed.db.execute(
            "UPDATE cards SET checked_at = ? WHERE handle = ?", (seed.ts(days=-age - 1), card)
        )
    clock.advance(minutes=2)

    assert _kinds(both.call("start", {"agent": "chat"}), "card.rotation_due") == []
    assert repo.live_events(ctx.db) == []  # an interactive start raises nothing

    scheduled = both.call("start", SCHEDULED)
    assert _kinds(scheduled, "card.rotation_due") == [cards[0]]  # ceil(5 cards / 12 passes) = 1
    [item] = [w for w in scheduled.data.work if w.kind.value == "card.rotation_due"]
    assert item.next.args["handle"] == cards[0]

    # a card written to (or kept) no longer waits for its decision, even one marked handled
    handled = both.call("next", {"session": scheduled.data.session, "handled": [item.event]})
    assert handled.ok
    assert repo.rotation_offered(ctx.db) == [cards[0]]
    reply = both.call(
        "card",
        {
            "op": "check",
            "card": cards[0],
            "outcome": "Still live.",
            "session": scheduled.data.session,
        },
    )
    assert reply.ok, reply.error
    assert repo.rotation_offered(ctx.db) == []


def test_upkeep_work_left_over_never_wakes_another_pass(ctx: Context, seed: Any) -> None:
    seed.card("Card")
    tick.refresh_upkeep_work(ctx)
    assert [e.kind.value for e in repo.live_events(ctx.db)] == ["card.rotation_due"]
    assert repo.count_undelivered(ctx.db) == 0


def _fields(now: datetime, title: str, day: int) -> EventFields:
    start = (now + timedelta(days=day)).replace(hour=10, minute=0, second=0, microsecond=0)
    return EventFields(title=title, start=start, end=start + timedelta(hours=1))


def test_unlabelled_events_in_the_next_week_are_offered_once_each_and_close_when_labelled(
    ctx: Context, seed: Any, fake: FakeProvider, clock: ManualClock
) -> None:
    now = clock.now()
    calendar = fake.calendar
    calendar.add_source("calendar:second")
    seed.source("calendar:second")
    ctx = replace(
        ctx,
        sources=SourceRouter(
            mail=ctx.sources.mail,
            calendar={"calendar:test": calendar, "calendar:second": calendar},
            contacts=ctx.sources.contacts,
        ),
    )
    app = App(ctx, {**HANDLERS, **MEMORY_HANDLERS}, HOOKS)
    calendar.add_event("calendar:test", _fields(now, "Dentist", 2), uid="d")
    calendar.add_event("calendar:test", _fields(now, "Standup", 3), uid="s")  # on both calendars
    calendar.add_event("calendar:second", _fields(now, "Standup", 3), uid="s")
    calendar.add_event("calendar:test", _fields(now, "Holiday", 4), uid="h")
    calendar.add_event("calendar:test", _fields(now, "Conference", 9), uid="c")  # beyond the week
    clock.advance(minutes=2)

    first = app.call("start", SCHEDULED)
    labels = [w for w in first.data.work if w.kind.value == "calendar.label_needed"]
    assert len(labels) == 3  # Dentist, Standup (once), Holiday; not the one in nine days
    assert all("Dentist" not in w.summary and "Standup" not in w.summary for w in labels)

    # Giving one a category closes its item at once; the other copy's handle does the same job.
    held = labels[0]
    given = app.call(
        "keep",
        {
            "kind": "label",
            "owner": held.subject,
            "text": "health",
            "reason": "r",
            "session": first.data.session,
        },
    )
    assert given.ok, given.error
    live = [e.subject for e in repo.live_events(ctx.db) if e.kind.value == "calendar.label_needed"]
    assert held.subject not in live
    assert len(live) == 2

    clock.advance(hours=1)
    later = app.call("start", SCHEDULED)
    assert len([w for w in later.data.work if w.kind.value == "calendar.label_needed"]) == 2
