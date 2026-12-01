"""Work items and notices: one event, one harness line, one exact call (A-9, E-4, E-6).

Contract: docs/contracts/07-attention.md (Delivery) and 03-envelope-errors.md.
"""

from pydantic import JsonValue

from chamberlain.attention.models import EventRow
from chamberlain.domain.events import EventKind
from chamberlain.memory.labels import CATEGORIES
from chamberlain.schema.base import ToolName
from chamberlain.schema.envelope import NextStep, Notice
from chamberlain.schema.tools import WorkItem


def next_step(event: EventRow) -> NextStep:
    """The one call that deals with the event. Always validates against its tool (E-4)."""
    subject = event.subject
    kind = event.kind
    if kind is EventKind.OPERATION_UNCERTAIN and subject is not None:
        return NextStep(
            tool=ToolName.OPEN,
            args={"handle": subject, "part": "summary"},
            why="Read what it was meant to do, then look for it yourself. Never do it twice.",
        )
    if kind is EventKind.SEND_MISSING and subject is not None:
        if event.attrs.reason == "missing":
            return NextStep(
                tool=ToolName.OPEN,
                args={"handle": subject, "part": "summary"},
                why="Read it, then look in the folder yourself. Never send twice.",
            )
        return NextStep(
            tool=ToolName.OPEN,
            args={"handle": subject, "part": "summary"},
            why="Read where it is. Do not send it again.",
        )
    if kind is EventKind.SOURCE_STALE and event.attrs.reason == "older_mail":
        return NextStep(
            tool=ToolName.DOCTOR,
            args={"check": "sources"},
            why="See the span, then ask the owner whether to read it.",
        )
    if kind in (EventKind.SOURCE_STALE, EventKind.SOURCE_SIGN_IN_NEEDED):
        return NextStep(
            tool=ToolName.DOCTOR,
            args={"check": "sources"},
            why="See which source has the problem.",
        )
    if kind in (EventKind.STORAGE_OVER_BUDGET, EventKind.STORAGE_ORPHANS):
        return NextStep(
            tool=ToolName.DOCTOR,
            args={"check": "storage", "metrics": True},
            why="See what is using the space.",
        )
    if kind is EventKind.SCHEDULE_PASS_DUE:
        return NextStep(
            tool=ToolName.NEXT,
            args={},
            why="Do the pass. Keep its short report with the run named in the item.",
        )
    if kind is EventKind.REPORT_DUE and subject is not None:
        return NextStep(
            tool=ToolName.OPEN,
            args={"handle": subject, "part": "body"},
            why="Read what to write, then keep the report under the run.",
        )
    if kind is EventKind.CALENDAR_CONFLICT and event.attrs.since and event.attrs.until:
        return NextStep(
            tool=ToolName.FIND,
            args={
                "scope": "calendar",
                "since": event.attrs.since,
                "until": event.attrs.until,
                "limit": 10,
            },
            why="List what is on every calendar then; open both events before deciding.",
        )
    if kind is EventKind.GRANT_TIDY_DUE:
        return NextStep(
            tool=ToolName.OPEN,
            args={"handle": event.handle, "part": "body"},
            why="Read the permissions and their recent use.",
        )
    if kind is EventKind.HARNESS_REVIEW:
        return NextStep(
            tool=ToolName.OPEN,
            args={"handle": event.handle, "part": "body"},
            why="Read the list, then keep what you find. Leave it out of any report.",
        )
    if kind is EventKind.USER_NOTE:
        if event.attrs.note_id is not None:
            return NextStep(
                tool=ToolName.OPEN,
                args={"handle": event.handle, "part": "body"},
                why="Read the owner's note, open its card for context, then mark it handled.",
            )
        return NextStep(
            tool=ToolName.NEXT,
            args={},
            why="The note is in the line above. Act on it, then mark it handled.",
        )
    if kind is EventKind.ACTION_DUE and event.attrs.card is not None:
        return NextStep(
            tool=ToolName.OPEN,
            args={"handle": event.attrs.card, "part": "summary"},
            why="Read the card's goal and current position, then finish or reschedule the action.",
        )
    if kind is EventKind.REMINDER_DUE and event.attrs.card is not None:
        return NextStep(
            tool=ToolName.OPEN,
            args={"handle": event.attrs.card, "part": "summary"},
            why="Check whether the appointment changed. The owner acknowledges it in the viewer."
            if event.attrs.reason == "appointment"
            else "Read the card, then act or schedule another check-in.",
        )
    if kind is EventKind.CARD_ROTATION_DUE and event.attrs.card is not None:
        return NextStep(
            tool=ToolName.OPEN,
            args={"handle": event.attrs.card, "part": "summary"},
            why="Read it, then keep it (card op check, with why), update or trim it, merge it, "
            "or close it.",
        )
    if kind is EventKind.CALENDAR_LABEL_NEEDED and subject is not None:
        return NextStep(
            tool=ToolName.OPEN,
            args={"handle": subject, "part": "summary"},
            why="keep label: owner this event, a reason, text one of "
            + ", ".join(CATEGORIES)
            + " (+|title).",
        )
    if kind is EventKind.OWNER_ACTION_ANSWERED and subject is not None:
        return NextStep(
            tool=ToolName.OPEN,
            args={"handle": subject, "part": "summary"},
            why="Read the recorded answer and continue the work.",
        )
    if kind is EventKind.MAIL_NEW_UNMATCHED and subject is not None:
        args: dict[str, JsonValue] = {"scope": "mail", "source": subject, "pending_only": True}
        if event.attrs.reason == "sent":
            args["folder"] = "sent"
        if event.attrs.since is not None:
            args["since"] = event.attrs.since
        args["limit"] = 25
        why = "List the new mail; open only what you need."
        if event.attrs.reason == "sent":
            why = "List what you sent; see whether it settles a card."
        return NextStep(tool=ToolName.FIND, args=args, why=why)
    if subject is not None:
        return NextStep(
            tool=ToolName.OPEN,
            args={"handle": subject, "part": "summary"},
            why="Read it before deciding.",
        )
    return NextStep(
        tool=ToolName.DOCTOR, args={"check": "all"}, why="Check the harness for details."
    )


def work_item(event: EventRow) -> WorkItem:
    return WorkItem(
        event=event.handle,
        kind=event.kind,
        subject=event.subject,
        summary=event.summary,
        next=next_step(event),
    )


def notice(event: EventRow) -> Notice:
    return Notice(event=event.handle, kind=event.kind, summary=event.summary, next=next_step(event))
