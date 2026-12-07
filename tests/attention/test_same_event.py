# pyright: reportAttributeAccessIssue=false, reportOptionalMemberAccess=false
"""One real event on two calendars is one event (owner ruling 2026-11-25)."""

from datetime import UTC, datetime, timedelta
from typing import Any

from chamberlain.app.context import Context
from chamberlain.app.core import App
from chamberlain.attention.collect import collect
from chamberlain.attention.detectors.calendar import calendar_conflict
from chamberlain.attention.handlers import HANDLERS, HOOKS
from chamberlain.attention.models import CalendarSlot, DetectorInput
from chamberlain.connectors.fake import FakeProvider
from chamberlain.domain.calendar import EventFields
from chamberlain.memory import repo as memory_repo
from chamberlain.memory.handlers import HANDLERS as MEMORY_HANDLERS
from chamberlain.ports.clock import ManualClock
from chamberlain.surface.viewer.pages import _merge  # pyright: ignore[reportPrivateUsage]

DAY = datetime(2026, 12, 1, tzinfo=UTC)


def slot(source: str, title: str, hour: float, hours: float, location: str = "") -> CalendarSlot:
    start = DAY + timedelta(hours=hour)
    return CalendarSlot(
        source, f"{source}-{title}", f"uid-{source}-{title}", start,
        start + timedelta(hours=hours), f"fp-{source}-{title}", title=title, location=location,
    )  # fmt: skip


def test_copies_entered_separately_never_clash_but_a_real_overlap_does() -> None:
    slots = (
        # The same flight on the owner's and Alex's calendars, worded differently.
        slot("calendar:primary", "Flight BA 123 to Rome", 9, 2),
        slot("calendar:icloud-shared", "BA123 LHR-FCO", 9, 2.1),
        # The same dinner, entered by each of them.
        slot("calendar:primary", "Dinner with Sam", 19, 2, "Corner Bistro Old Street"),
        slot("calendar:kcl", "Sam dinner", 19, 2, "Corner Bistro, Old Street"),
        # A real clash with the dinner.
        slot("calendar:kcl", "Seminar talk", 20, 1),
    )
    found = list(calendar_conflict(DetectorInput(now=DAY, calendar_slots=slots)))
    assert len(found) == 1
    assert "20:00" in found[0].summary


def test_the_viewer_shows_one_event_entered_on_two_calendars_once() -> None:
    def row(source: str, title: str, start: str, end: str, location: str = "") -> dict[str, object]:
        return {
            "source": source, "title": title, "location": location, "all_day": False,
            "first_day": "2026-12-01", "last_day": "2026-12-01", "start_time": start,
            "end_time": end, "start": f"2026-12-01T{start}:00Z",
        }  # fmt: skip

    merged = _merge(
        [
            row("calendar:primary", "Flight BA 123 to Rome", "09:00", "11:00"),
            row("calendar:icloud", "BA123 LHR-FCO", "09:00", "11:05"),
            row("calendar:kcl", "Seminar talk", "09:00", "10:00"),
        ],
        {"calendar:primary": "Primary", "calendar:icloud": "Calendar", "calendar:kcl": "KCL"},
    )
    assert len(merged) == 2
    flight = next(m for m in merged if "BA" in str(m["title"]))
    assert flight["calendars"] == ["Primary", "Calendar"]


def test_a_recorded_pair_is_not_flagged_again_and_forgetting_it_brings_the_flag_back(
    ctx: Context, seed: Any, fake: FakeProvider, clock: ManualClock
) -> None:
    app = App(ctx, {**HANDLERS, **MEMORY_HANDLERS}, HOOKS)
    start = clock.now() + timedelta(days=1)
    for title, offset in (("Supervision", 0), ("Dentist", 30)):
        begin = start + timedelta(minutes=offset)
        fields = EventFields(title=title, start=begin, end=begin + timedelta(hours=1))
        fake.calendar.add_event("calendar:test", fields, uid=title)
    session = app.call("start", {"agent": "chat"}).data.session
    hits = app.call("find", {"session": session, "scope": "calendar", "query": ""}).data.hits
    [one, two] = [h.handle for h in hits]

    def flagged() -> list[str]:
        slots = collect(ctx).data.calendar_slots
        pairs = frozenset(memory_repo.event_pairs_since(ctx.db, "2000-01-01"))
        data = DetectorInput(now=clock.now(), calendar_slots=slots, decided_pairs=pairs)
        return [d.summary for d in calendar_conflict(data)]

    assert len(flagged()) == 1
    kept = {"session": session, "kind": "pair", "owner": one, "from_handle": two}
    assert app.call("keep", {**kept, "text": "no_clash", "reason": "Her own plan"}).ok
    assert flagged() == []
    assert app.call("forget", {"session": session, "handle": two, "owner": one}).ok
    assert len(flagged()) == 1


def test_likely_duplicates_are_suggested_and_a_recorded_same_shows_once_in_the_viewer() -> None:
    twins = (
        slot("calendar:primary", "Candlelight concert", 19, 2),
        slot("calendar:primary", "Candlelight concert (4 tickets)", 19, 2),
    )
    [suggestion] = calendar_conflict(DetectorInput(now=DAY, calendar_slots=twins))
    assert "Possible duplicate" in suggestion.summary
    row = {
        "source": "calendar:primary", "location": "", "all_day": False, "first_day": "2026-12-01",
        "last_day": "2026-12-01", "start_time": "19:00", "end_time": "21:00",
        "start": "2026-12-01T19:00:00Z",
    }  # fmt: skip
    rows = [
        {**row, "title": "Candlelight concert (4 tickets)", "identity": "b" * 64},
        {**row, "title": "Tickets: Candlelight", "identity": "a" * 64},
    ]
    assert len(_merge(rows, {})) == 2
    assert len(_merge(rows, {}, {("a" * 64, "b" * 64)})) == 1
