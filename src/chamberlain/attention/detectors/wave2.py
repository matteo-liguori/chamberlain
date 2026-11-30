"""Detectors fed by the viewer and runs, and the calendar conflict.

`calendar.conflict` reads the owner's events collected from every calendar. `user.note` comes
from the viewer's notes,
`update.available` from the update checker's recorded tag and `schedule.pass_due` from the
schedule record (the runs track's tables, read through `collect`). A detector only reads
`DetectorInput` (A-5).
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
from chamberlain.domain.same_event import same_event
from chamberlain.domain.timefmt import ts
from chamberlain.limits import SUMMARY_MAX

NOTE_PREFIX = "Note from the user: "


def owner_action_answered(data: DetectorInput) -> Iterable[EventDraft]:
    for action in data.owner_answers:
        yield draft(EventKind.OWNER_ACTION_ANSWERED, action, "The owner answered an action.")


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
        lead = "Possible clash" if possible else "Two events overlap"
        tail = (
            ": one is on an information-only calendar; judge if it affects the owner"
            if possible
            else ""
        )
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


def user_note(data: DetectorInput) -> Iterable[EventDraft]:
    """Show general notes inline and point to the full text for card notes."""
    for note in data.notes:
        summary = (
            (NOTE_PREFIX + note.text)[:SUMMARY_MAX]
            if note.card is None
            else f"Owner note #{note.id} on this card."
        )
        yield draft(
            EventKind.USER_NOTE,
            note.card,
            summary,
            EventAttrs(note_id=note.id if note.card is not None else None),
            discriminator=str(note.id),
        )


def update_available(data: DetectorInput) -> Iterable[EventDraft]:
    if data.update_tag:
        yield draft(
            EventKind.UPDATE_AVAILABLE,
            None,
            f"A newer release, {data.update_tag}, is available. Offer to tell the user.",
            EventAttrs(),
            discriminator=data.update_tag,
        )


def schedule_pass_due(data: DetectorInput) -> Iterable[EventDraft]:
    """One event for the pass being worked, else for the oldest pass that is due (A-2).

    A second due pass waits its turn, so the session working the first never gets its item.
    """
    running = [run for run in data.runs_due if run.state == "running"]
    waiting = [run for run in data.runs_due if run.state == "due"][:1]
    for run in running or waiting:
        yield draft(
            EventKind.SCHEDULE_PASS_DUE,
            run.handle,
            f"The {run.kind} pass {run.schedule} for {run.day} is due ({run.handle}). "
            "Use the final report item to finish the pass.",
            EventAttrs(reason=run.kind),
        )


def report_due(data: DetectorInput) -> Iterable[EventDraft]:
    """Ask each running pass to keep its own update, even when earlier text exists."""
    for run in data.runs_due:
        if run.state == "running" and not run.has_report and run.outline is not None:
            target = (
                f"update the daily report under {run.report_owner}"
                if run.report_owner
                else f"write its report under {run.handle}"
            )
            yield draft(
                EventKind.REPORT_DUE,
                run.outline,
                f"Last step of the {run.schedule} pass for {run.day}: {target}. "
                "Open this item for what to write.",
                EventAttrs(reason=run.kind),
            )


def harness_review(data: DetectorInput) -> Iterable[EventDraft]:
    """One event per open review round; the round ends when the agent handles it (review track).

    It comes after every pass item, so it never delays the work or the report.
    """
    for review in data.reviews:
        yield draft(
            EventKind.HARNESS_REVIEW,
            None,
            "Review how the harness is being used. Open this item for the list to read.",
            EventAttrs(),
            discriminator=str(review.id),
        )
