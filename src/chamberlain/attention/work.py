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


def _open(handle: str, part: str, why: str) -> NextStep:
    return NextStep(tool=ToolName.OPEN, args={"handle": handle, "part": part}, why=why)


def _doctor(args: dict[str, JsonValue], why: str) -> NextStep:
    return NextStep(tool=ToolName.DOCTOR, args=args, why=why)


def next_step(event: EventRow) -> NextStep:
    """The one call that deals with the event. Always validates against its tool (E-4)."""
    subject = event.subject
    kind = event.kind
    attrs = event.attrs
    if kind is EventKind.OPERATION_UNCERTAIN and subject is not None:
        return _open(
            subject,
            "summary",
            "Read what it was meant to do, then look for it yourself. Never do it twice.",
        )
    if kind is EventKind.SEND_MISSING and subject is not None:
        return _open(
            subject,
            "summary",
            "Read it, then look in the folder yourself. Never send twice."
            if attrs.reason == "missing"
            else "Read where it is. Do not send it again.",
        )
    if kind is EventKind.SOURCE_STALE and attrs.reason == "older_mail":
        return _doctor({"check": "sources"}, "See the span, then ask the owner whether to read it.")
    if kind in (EventKind.SOURCE_STALE, EventKind.SOURCE_SIGN_IN_NEEDED):
        return _doctor({"check": "sources"}, "See which source has the problem.")
    if kind in (EventKind.STORAGE_OVER_BUDGET, EventKind.STORAGE_ORPHANS):
        return _doctor({"check": "storage", "metrics": True}, "See what is using the space.")
    if kind is EventKind.SCHEDULE_PASS_DUE:
        return NextStep(
            tool=ToolName.NEXT,
            args={},
            why="Do the pass. Keep its short report with the run named in the item.",
        )
    if kind is EventKind.REPORT_DUE and subject is not None:
        return _open(subject, "body", "Read what to write, then keep the report under the run.")
    if kind is EventKind.CALENDAR_CONFLICT and attrs.since and attrs.until:
        return NextStep(
            tool=ToolName.FIND,
            args={"scope": "calendar", "since": attrs.since, "until": attrs.until, "limit": 10},
            why="List what is on every calendar then; open both events before deciding.",
        )
    if kind is EventKind.GRANT_TIDY_DUE:
        return _open(event.handle, "body", "Read the permissions and their recent use.")
    if kind is EventKind.HARNESS_REVIEW:
        return _open(
            event.handle,
            "body",
            "Read the list, then keep what you find. Leave it out of any report.",
        )
    if kind is EventKind.USER_NOTE:
        if attrs.note_id is not None:
            return _open(
                event.handle,
                "body",
                "Read the owner's note, open its card for context, then mark it handled.",
            )
        return NextStep(
            tool=ToolName.NEXT,
            args={},
            why="The note is in the line above. Act on it, then mark it handled.",
        )
    if kind is EventKind.ACTION_DUE and attrs.card is not None:
        return _open(
            attrs.card,
            "summary",
            "Read the card's goal and current position, then finish or reschedule the action.",
        )
    if kind is EventKind.REMINDER_DUE and attrs.card is not None:
        return _open(
            attrs.card,
            "summary",
            "Check whether the appointment changed. The owner acknowledges it in the viewer."
            if attrs.reason == "appointment"
            else "Read the card, then act or schedule another check-in.",
        )
    if kind is EventKind.CARD_ROTATION_DUE and attrs.card is not None:
        return _open(
            attrs.card,
            "summary",
            "Read it, then keep it (card op check, with why), update or trim it, merge it, "
            "or close it.",
        )
    if kind is EventKind.CALENDAR_LABEL_NEEDED and subject is not None:
        return _open(
            subject,
            "summary",
            "keep label: owner this event, a reason, text one of "
            + ", ".join(CATEGORIES)
            + " (+|title).",
        )
    if kind is EventKind.OWNER_ACTION_ANSWERED and subject is not None:
        return _open(subject, "summary", "Read the recorded answer and continue the work.")
    if kind is EventKind.MAIL_NEW_UNMATCHED and subject is not None:
        sent = attrs.reason == "sent"
        args: dict[str, JsonValue] = {"scope": "mail", "source": subject, "pending_only": True}
        if sent:
            args["folder"] = "sent"
        if attrs.since is not None:
            args["since"] = attrs.since
        args["limit"] = 25
        return NextStep(
            tool=ToolName.FIND,
            args=args,
            why="List what you sent; see whether it settles a card."
            if sent
            else "List the new mail; open only what you need.",
        )
    if subject is not None:
        return _open(subject, "summary", "Read it before deciding.")
    return _doctor({"check": "all"}, "Check the harness for details.")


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
