"""Calendar detectors: the clash between events and events still without a category.

`calendar.conflict` reads the owner's events collected from every calendar. A detector only
reads `DetectorInput` (A-5).
"""

import hashlib
from collections.abc import Iterable
from datetime import datetime

from chamberlain.attention.models import (
    CalendarSlot,
    DetectorInput,
    EventAttrs,
    EventDraft,
    draft,
)
from chamberlain.attention.tuning import CONFLICT_MAX
from chamberlain.domain.events import EventKind
from chamberlain.domain.same_event import same_event, words
from chamberlain.domain.timefmt import ts
from chamberlain.limits import SUMMARY_MAX


def _one_each(slots: Iterable[CalendarSlot]) -> list[CalendarSlot]:
    """Sorted by start, with a copy of an event held by two calendars counted once (the copy on
    a commitment calendar is the one kept)."""
    seen: set[tuple[str, datetime] | str] = set()
    unique: list[CalendarSlot] = []
    for slot in sorted(slots, key=lambda s: (s.start, s.information_only, s.source, s.locator)):
        if (slot.uid, slot.start) in seen or slot.fingerprint in seen:
            continue
        if any(_copies(kept, slot) for kept in reversed(unique[-20:])):
            continue  # one real event entered on two calendars (owner ruling 2026-11-25)
        seen.update({(slot.uid, slot.start), slot.fingerprint})
        unique.append(slot)
    return unique


def _copies(kept: CalendarSlot, slot: CalendarSlot) -> bool:
    return kept.source != slot.source and same_event(
        kept.start,
        kept.end,
        kept.title,
        kept.location,
        slot.start,
        slot.end,
        slot.title,
        slot.location,
    )


def calendar_conflict(data: DetectorInput) -> Iterable[EventDraft]:
    """One event for each pair of the owner's events that overlap, the earliest few (A-26).

    The line names the time and the calendars, never the titles: those are remote text."""
    slots = _one_each(data.calendar_slots)
    found: list[tuple[CalendarSlot, CalendarSlot]] = []
    for index, first in enumerate(slots):
        for second in slots[index + 1 :]:
            if second.start >= first.end:
                break
            if tuple(sorted((first.identity, second.identity))) in data.decided_pairs:
                continue  # the agent recorded this pair: the same event, or checked, no clash
            if first.information_only and second.information_only:
                continue  # other people's plans overlapping each other: not the owner's clash
            found.append((first, second))
    for first, second in found[:CONFLICT_MAX]:
        begins, ends = second.start, min(first.end, second.end)
        key = f"{first.source}|{first.locator}|{first.start}|{second.source}|{second.locator}"
        where = (
            first.source if first.source == second.source else f"{first.source}, {second.source}"
        )
        possible = first.information_only or second.information_only
        twin = (first.start, first.end) == (second.start, second.end) and bool(
            words(first.title) & words(second.title)
        )  # same times and shared title words: likely one event entered twice
        lead = (
            "Possible duplicate" if twin else "Possible clash" if possible else "Two events overlap"
        )
        tail = (
            ": one is on an information-only calendar; judge if it affects the owner"
            if possible
            else ""
        )
        if twin:
            tail = ": same times, shared title words; if one event, record the pair as same"
        yield draft(
            EventKind.CALENDAR_CONFLICT,
            None,
            (
                f"{lead} on {begins:%Y-%m-%d} from {begins:%H:%M} to {ends:%H:%M} UTC "
                f"({where}){tail}."
            )[:SUMMARY_MAX],
            EventAttrs(
                source=first.source,
                since=ts(begins),
                until=ts(ends),
                reason="possible" if possible else None,
            ),
            bump=-20 if possible else 0,
            discriminator=hashlib.sha256(f"{key}|{second.start}".encode()).hexdigest()[:12],
        )


def calendar_label_needed(data: DetectorInput) -> Iterable[EventDraft]:
    """One event for each upcoming calendar event without a category (found at pass start).

    The line names the handle and time, never the title: that is remote text (E-8)."""
    for need in data.unlabelled:
        yield draft(
            EventKind.CALENDAR_LABEL_NEEDED,
            need.handle,
            f"Event {need.handle} on {need.start:%Y-%m-%d %H:%M} UTC has no category.",
            EventAttrs(since=ts(need.start)),
            discriminator=need.identity,
        )
