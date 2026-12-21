"""Write intents: the canonical, complete description of one write."""

from enum import StrEnum
from typing import Annotated, Literal, Self

from pydantic import AliasChoices, Field, model_validator

from chamberlain.domain.calendar import EventFields
from chamberlain.limits import MAIL_BODY_MAX, MARK_READ_MAX, MOVE_BATCH_MAX
from chamberlain.schema.base import (
    OUTSIDE_SOURCE,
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


Subject = Annotated[str, Field(max_length=500, pattern=r"^[^\r\n]*$")]
"""No CR or LF (W-5)."""


class AttachmentRef(Model):
    """An attachment comes only from the artifact store, matched by hash (W-3)."""

    artifact: ArtifactHandle
    sha256: Sha256
    filename: str = Field(min_length=1, max_length=200, pattern=r"^[^\\/\r\n]+$")


class _Compose(Model):
    source: SourceId
    to: tuple[EmailAddress, ...] = ()
    cc: tuple[EmailAddress, ...] = ()
    bcc: tuple[EmailAddress, ...] = ()
    subject: Subject
    body: str = Field(max_length=MAIL_BODY_MAX)
    body_format: Literal["plain", "html"] = "plain"
    attachments: tuple[AttachmentRef, ...] = ()
    reply_to: MessageHandle | None = None
    high_importance: bool = False
    message_id: str | None = None
    """The RFC Message-ID. Assigned by the harness at propose time (W-2)."""


class MailSend(_Compose):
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
    draft: MessageHandle
    expected_sha256: Sha256


class MailDraftDiscard(Model):
    kind: Literal[IntentKind.MAIL_DRAFT_DISCARD] = IntentKind.MAIL_DRAFT_DISCARD
    source: SourceId
    draft: MessageHandle
    expected_sha256: Sha256


class _MailBatch(Model):
    """One batch from one folder, including a batch of one."""

    source: SourceId
    messages: tuple[MessageHandle, ...] = Field(min_length=1, max_length=MOVE_BATCH_MAX)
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
    to_folder: str = Field(min_length=1, validation_alias=AliasChoices("to_folder", "folder"))
    mark_read: bool = False


class MailTrash(_MailBatch):
    kind: Literal[IntentKind.MAIL_TRASH] = IntentKind.MAIL_TRASH


class MailMarkRead(Model):
    kind: Literal[IntentKind.MAIL_MARK_READ] = IntentKind.MAIL_MARK_READ
    source: SourceId
    messages: tuple[MessageHandle, ...] = Field(min_length=1, max_length=MARK_READ_MAX)
    read: bool = True


EventScope = Literal["occurrence", "series"]
"""Which part of a repeating event a change or cancel reaches (P-25): one occurrence, or the
whole series. A single event takes no scope."""


class CalendarCreate(Model):
    kind: Literal[IntentKind.CALENDAR_CREATE] = IntentKind.CALENDAR_CREATE
    source: SourceId
    event: EventFields
    uid: str | None = None
    """Assigned by the harness at propose time; the reconcile token (W-2)."""


class CalendarUpdate(Model):
    kind: Literal[IntentKind.CALENDAR_UPDATE] = IntentKind.CALENDAR_UPDATE
    source: SourceId
    event_ref: CalendarEventHandle
    expected_etag: str = Field(min_length=1)
    event: EventFields
    scope: EventScope | None = None
    """Needed for a repeating event: `occurrence` with an occurrence's handle, `series` with
    the series' handle (`view.series` on an occurrence). A single event takes none."""


class CalendarDelete(Model):
    kind: Literal[IntentKind.CALENDAR_DELETE] = IntentKind.CALENDAR_DELETE
    source: SourceId
    event_ref: CalendarEventHandle
    expected_etag: str = Field(min_length=1)
    scope: EventScope | None = None


class CalendarRespond(Model):
    """Answer an invitation received: change only this calendar owner's own answer."""

    kind: Literal[IntentKind.CALENDAR_RESPOND] = IntentKind.CALENDAR_RESPOND
    source: SourceId
    event_ref: CalendarEventHandle
    expected_etag: str = Field(min_length=1)
    response: Literal["accepted", "tentative", "declined"]
    organiser: EmailAddress | None = None
    """Who gets the answer. Completed by the harness from the stored event (W-1)."""


class OutsideCategory(StrEnum):
    FORM_FILL = "form_fill"
    FORM_SUBMIT = "form_submit"
    FORM_SUBMIT_CONFIRMED = "form_submit_confirmed"
    PORTAL_READ = "portal_read"
    DOWNLOAD = "download"
    OTHER = "other"


OneLine = Annotated[str, Field(pattern=r"^[^\r\n]*$")]


class OutsideAction(Model):
    """Something the assistant does outside Chamberlain's tools that changes something or acts
    as the owner (04-writes W-44). The harness never does it and never checks it (W-46)."""

    kind: Literal[IntentKind.OUTSIDE_ACTION] = IntentKind.OUTSIDE_ACTION
    source: Literal["outside:owner"] = OUTSIDE_SOURCE  # pyright: ignore[reportAssignmentType]
    where: OneLine = Field(min_length=1, max_length=80)
    """The site, portal or app."""
    what: OneLine = Field(min_length=1, max_length=300)
    """What it will do, in plain words."""
    enters: OneLine = Field(default="", max_length=300)
    """What it will enter or submit."""
    category: OutsideCategory
    enters_password: bool
    """A portal sign-in using a credential. Requires a matching standing permission."""
    pays: bool
    accepts_terms: bool
    """Payment and acceptance of terms are always done by the owner (W-45)."""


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
WriteIntent = Annotated[MailIntent | CalendarIntent | OutsideAction, Field(discriminator="kind")]


class Reach(StrEnum):
    """Who a write reaches besides the owner. The send rule (`safety/policy.py`) reads it."""

    OTHERS = "others"
    """Always goes to other people: a send."""
    GUESTS = "guests"
    """Tells other people when the event has or names guests."""
    AS_OWNER = "as_owner"
    """Acts as the owner outside Chamberlain."""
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
    IntentKind.OUTSIDE_ACTION: Reach.AS_OWNER,
}
"""Every intent kind. A kind missing here needs the owner (the send rule fails closed)."""

SENDS = frozenset(k for k, reach in REACH.items() if reach is Reach.OTHERS)
"""The kinds the hourly cap counts and a standing permission must name recipients for."""


HARNESS_COMPLETED_FIELDS = frozenset({"message_id", "uid", "from_folder", "organiser"})
"""Fields the agent leaves empty; the harness fills them before hashing (W-1, W-2)."""


def attachments_of(intent: WriteIntent) -> tuple[AttachmentRef, ...]:
    return (
        intent.attachments if isinstance(intent, MailSend | MailDraftSave | MailDraftUpdate) else ()
    )
