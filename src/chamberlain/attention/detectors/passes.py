"""Detectors fed by the viewer's notes and answers, the update checker and the runs track.

`user.note` comes from the viewer's notes, `update.available` from the update checker's
recorded tag and `schedule.pass_due` from the schedule record (the runs track's tables, read
through `collect`). A detector only reads `DetectorInput` (A-5).
"""

from collections.abc import Iterable

from chamberlain.attention.models import DetectorInput, EventAttrs, EventDraft, draft
from chamberlain.domain.events import EventKind
from chamberlain.limits import SUMMARY_MAX

NOTE_PREFIX = "Note from the user: "


def owner_action_answered(data: DetectorInput) -> Iterable[EventDraft]:
    for action in data.owner_answers:
        yield draft(EventKind.OWNER_ACTION_ANSWERED, action, "The owner answered an action.")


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
