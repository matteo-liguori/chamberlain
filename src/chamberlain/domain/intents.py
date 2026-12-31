"""Write intents: the canonical, complete description of one write.

Each field's `title` is its one-line meaning, which `guide <kind>` shows the agent (the tool
schema it always carries leaves titles out)."""

from enum import StrEnum
from typing import Annotated, Literal, Self

from pydantic import AliasChoices, Field, model_validator

from chamberlain.domain.calendar import EventFields
from chamberlain.limits import MAIL_BODY_MAX, MARK_READ_MAX, MOVE_BATCH_MAX
from chamberlain.schema.base import (
    ArtifactHandle,
    CalendarEventHandle,
    EmailAddress,
    MessageHandle,
    Model,
    Sha256,
    SourceId,
)


class IntentKind(StrEnum):
    MAIL_SEND = "mail.send"
    MAIL_DRAFT_SAVE = "mail.draft_save"
    MAIL_DRAFT_UPDATE = "mail.draft_update"
    MAIL_DRAFT_DISCARD = "mail.draft_discard"
    MAIL_MOVE = "mail.move"
    MAIL_TRASH = "mail.trash"
    MAIL_MARK_READ = "mail.mark_read"
    CALENDAR_CREATE = "calendar.create"
    CALENDAR_UPDATE = "calendar.update"
    CALENDAR_DELETE = "calendar.delete"
    CALENDAR_RESPOND = "calendar.respond"
    OUTSIDE_ACTION = "outside.action"
    """No write: names a standing permission for work outside Chamberlain, and old records."""


Subject = Annotated[str, Field(max_length=500, pattern=r"^[^\r\n]*$")]
"""No CR or LF (W-5)."""


class AttachmentRef(Model):
    """An attachment comes only from the artifact store, matched by hash (W-3)."""

    artifact: ArtifactHandle = Field(title="Stored item to attach, from keep.")
    sha256: Sha256 = Field(title="That item's sha256.")
    filename: str = Field(
        min_length=1,
        max_length=200,
        pattern=r"^[^\\/\r\n]+$",
        title="Name the reader sees.",
    )


_MAILBOX = "Mailbox, as start names it."
_CALENDAR = "Calendar, as start names it."
_DRAFT = "The saved draft."
_DRAFT_HASH = "raw_sha256 from opening the draft."
_EVENT = "The event's handle."
_ETAG = "etag from opening the event."
_SCOPE = (
    "Repeating events only: occurrence (with its handle) or series (with view.series, the "
    "series' handle)."
)


class _Compose(Model):
    source: SourceId = Field(title=_MAILBOX)
    to: tuple[EmailAddress, ...] = Field(default=(), title="Recipients.")
    cc: tuple[EmailAddress, ...] = Field(default=(), title="Copied recipients.")
    bcc: tuple[EmailAddress, ...] = Field(default=(), title="Hidden recipients.")
    subject: Subject = Field(title="One line.")
    body: str = Field(max_length=MAIL_BODY_MAX, title="The whole text.")
    body_format: Literal["plain", "html"] = Field(default="plain", title="How body is written.")
    attachments: tuple[AttachmentRef, ...] = Field(default=(), title="Stored items to attach.")
    reply_to: MessageHandle | None = Field(default=None, title="Message this replies to.")
    high_importance: bool = Field(default=False, title="Mark it important.")
    message_id: str | None = None
    """The RFC Message-ID. Assigned by the harness at propose time (W-2)."""


class MailSend(_Compose):
    """Needs at least one address in `to`, and a subject."""

    kind: Literal[IntentKind.MAIL_SEND] = IntentKind.MAIL_SEND

    @model_validator(mode="after")
    def _sendable(self) -> Self:
        if not self.to:
            raise ValueError("a send needs at least one address in `to`")
        if not self.subject:
            raise ValueError("a send needs a subject")
        return self


class MailDraftSave(_Compose):
    kind: Literal[IntentKind.MAIL_DRAFT_SAVE] = IntentKind.MAIL_DRAFT_SAVE


class MailDraftUpdate(_Compose):
    kind: Literal[IntentKind.MAIL_DRAFT_UPDATE] = IntentKind.MAIL_DRAFT_UPDATE
    draft: MessageHandle = Field(title=_DRAFT)
    expected_sha256: Sha256 = Field(title=_DRAFT_HASH)


class MailDraftDiscard(Model):
    kind: Literal[IntentKind.MAIL_DRAFT_DISCARD] = IntentKind.MAIL_DRAFT_DISCARD
    source: SourceId = Field(title=_MAILBOX)
    draft: MessageHandle = Field(title=_DRAFT)
    expected_sha256: Sha256 = Field(title=_DRAFT_HASH)


class _MailBatch(Model):
    """One batch from one folder, including a batch of one."""

    source: SourceId = Field(title=_MAILBOX)
    messages: tuple[MessageHandle, ...] = Field(
        min_length=1, max_length=MOVE_BATCH_MAX, title="All from one folder."
    )
    from_folder: str | None = None
    """Completed by the harness; every message of a batch must be in this one folder."""

    @model_validator(mode="after")
    def _unique_messages(self) -> Self:
        if len(set(self.messages)) != len(self.messages):
            raise ValueError("messages repeats a handle")
        return self

    @property
    def handles(self) -> tuple[str, ...]:
        return self.messages


class MailMove(_MailBatch):
    kind: Literal[IntentKind.MAIL_MOVE] = IntentKind.MAIL_MOVE
    to_folder: str = Field(
        min_length=1,
        validation_alias=AliasChoices("to_folder", "folder"),
        title="Where they go.",
    )
    mark_read: bool = False
    """Completed by the harness from the owner's filing setting."""


class MailTrash(_MailBatch):
    kind: Literal[IntentKind.MAIL_TRASH] = IntentKind.MAIL_TRASH


class MailMarkRead(Model):
    kind: Literal[IntentKind.MAIL_MARK_READ] = IntentKind.MAIL_MARK_READ
    source: SourceId = Field(title=_MAILBOX)
    messages: tuple[MessageHandle, ...] = Field(
        min_length=1, max_length=MARK_READ_MAX, title="The messages."
    )
    read: bool = Field(default=True, title="False marks them unread.")


EventScope = Literal["occurrence", "series"]
"""Which part of a repeating event a change or cancel reaches (P-25): one occurrence, or the
whole series. A single event takes no scope."""


class CalendarCreate(Model):
    kind: Literal[IntentKind.CALENDAR_CREATE] = IntentKind.CALENDAR_CREATE
    source: SourceId = Field(title=_CALENDAR)
    event: EventFields = Field(title="The new event.")
    uid: str | None = None
    """Assigned by the harness at propose time; the reconcile token (W-2)."""


class CalendarUpdate(Model):
    kind: Literal[IntentKind.CALENDAR_UPDATE] = IntentKind.CALENDAR_UPDATE
    source: SourceId = Field(title=_CALENDAR)
    event_ref: CalendarEventHandle = Field(title=_EVENT)
    expected_etag: str = Field(min_length=1, title=_ETAG)
    event: EventFields = Field(title="The whole event as it should be, not only the changes.")
    scope: EventScope | None = Field(default=None, title=_SCOPE)


class CalendarDelete(Model):
    kind: Literal[IntentKind.CALENDAR_DELETE] = IntentKind.CALENDAR_DELETE
    source: SourceId = Field(title=_CALENDAR)
    event_ref: CalendarEventHandle = Field(title=_EVENT)
    expected_etag: str = Field(min_length=1, title=_ETAG)
    scope: EventScope | None = Field(default=None, title=_SCOPE)


class CalendarRespond(Model):
    """Answer an invitation received: change only this calendar owner's own answer."""

    kind: Literal[IntentKind.CALENDAR_RESPOND] = IntentKind.CALENDAR_RESPOND
    source: SourceId = Field(title=_CALENDAR)
    event_ref: CalendarEventHandle = Field(title=_EVENT)
    expected_etag: str = Field(min_length=1, title=_ETAG)
    response: Literal["accepted", "tentative", "declined"] = Field(title="The owner's answer.")
    organiser: EmailAddress | None = None
    """Who gets the answer. Completed by the harness from the stored event (W-1)."""


MailIntent = (
    MailSend
    | MailDraftSave
    | MailDraftUpdate
    | MailDraftDiscard
    | MailMove
    | MailTrash
    | MailMarkRead
)
CalendarIntent = CalendarCreate | CalendarUpdate | CalendarDelete | CalendarRespond
WriteIntent = Annotated[MailIntent | CalendarIntent, Field(discriminator="kind")]


class Reach(StrEnum):
    """Who a write reaches besides the owner. The send rule (`safety/policy.py`) reads it."""

    OTHERS = "others"
    """Always goes to other people: a send."""
    GUESTS = "guests"
    """Tells other people when the event has or names guests."""
    NO_ONE = "no_one"
    """Stays in the owner's own mailbox or calendar."""


REACH: dict[IntentKind, Reach] = {
    IntentKind.MAIL_SEND: Reach.OTHERS,
    IntentKind.MAIL_DRAFT_SAVE: Reach.NO_ONE,
    IntentKind.MAIL_DRAFT_UPDATE: Reach.NO_ONE,
    IntentKind.MAIL_DRAFT_DISCARD: Reach.NO_ONE,
    IntentKind.MAIL_MOVE: Reach.NO_ONE,
    IntentKind.MAIL_TRASH: Reach.NO_ONE,
    IntentKind.MAIL_MARK_READ: Reach.NO_ONE,
    IntentKind.CALENDAR_CREATE: Reach.GUESTS,
    IntentKind.CALENDAR_UPDATE: Reach.GUESTS,
    IntentKind.CALENDAR_DELETE: Reach.GUESTS,
    IntentKind.CALENDAR_RESPOND: Reach.GUESTS,
}
"""Every write kind. A kind missing here needs the owner (the send rule fails closed)."""

SENDS = frozenset(k for k, reach in REACH.items() if reach is Reach.OTHERS)
"""The kinds the hourly cap counts and a standing permission must name recipients for."""


ALLOW_DUPLICATE_REF = "_allow_duplicate"
"""Reserved key in a write's `refs`: the engine sets it to "1" when the grant allows a duplicate
send (R3)."""
HARNESS_COMPLETED_FIELDS = frozenset({"message_id", "uid", "from_folder", "organiser", "mark_read"})
"""Fields the agent leaves empty; the harness fills them before hashing (W-1, W-2)."""


def attachments_of(intent: WriteIntent) -> tuple[AttachmentRef, ...]:
    return (
        intent.attachments if isinstance(intent, MailSend | MailDraftSave | MailDraftUpdate) else ()
    )
