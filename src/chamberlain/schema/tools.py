"""Request and response shapes of the twelve tools.

One request and one response model per
tool; the registry (`schema/registry.py`) pairs them.
"""

import re
from datetime import UTC, date, datetime, time, timedelta
from enum import StrEnum
from typing import Annotated, Literal, Self

from pydantic import Field, StringConstraints, ValidationInfo, field_validator, model_validator

from chamberlain.domain.capabilities import CapabilityName, HealthState
from chamberlain.domain.events import EventKind, EventState
from chamberlain.domain.grants import GrantKind, GrantState, Requirement, StandingScope
from chamberlain.domain.intents import IntentKind, MailSend, WriteIntent
from chamberlain.domain.mail import FolderRole
from chamberlain.domain.operations import OperationState
from chamberlain.limits import (
    ACTION_TITLE_MAX,
    CARD_TITLE_MAX,
    COMPLEX_REASON_MAX,
    DIGEST_MAX_CHARS,
    EVIDENCE_MAX,
    FIND_LIMIT_MAX,
    FIX_MAX,
    GRANT_SUMMARY_MAX,
    GRANT_TITLE_MAX,
    NEXT_WORK_ITEMS_MAX,
    NOTE_MAX,
    OUTCOME_MAX,
    PAGE_CHARS,
    REASON_MAX,
    STAGE_NOTE_MAX,
    START_WORK_ITEMS,
    SUMMARY_MAX,
)
from chamberlain.schema.base import (
    ActionHandle,
    ArtifactHandle,
    CalendarEventHandle,
    CardHandle,
    ContactHandle,
    DispatchToken,
    EventHandle,
    EvidenceHandle,
    FileName,
    GrantHandle,
    Handle,
    MessageHandle,
    Model,
    NoteHandle,
    OperationHandle,
    Role,
    RunHandle,
    SessionHandle,
    Sha256,
    SourceId,
    Timestamp,
    WriteSourceId,
)
from chamberlain.schema.envelope import Content, ContentLine, NextStep
from chamberlain.schema.errors import ChamberlainError, ErrorCode

OUTSIDE_NOT_HERE = "Nothing outside Chamberlain is proposed, done or reported here."
OUTSIDE_FIX = (
    "If the owner asked for it, just do it. On your own initiative, do it only under a "
    "standing permission that start lists."
)
DATE_RANGE = "For a date range use since and until."
_ATTACHMENT_ID = r"^[A-Za-z0-9._-]{1,64}$"
OWNER_ASKS_MAX = 5
"""Asks a start lists, oldest first; the report lists every one."""

StageName = Literal["cards", "mail", "calendar", "maintenance", "report"]
"""The stages of a scheduled pass, in order (`runs/stages.py` says which events belong to which)."""


class ToolRequest(Model):
    """Base of every request (T-3)."""

    session: SessionHandle | None = None


# --- start, next, guide (attention) -----------------------------------------


class SourceStatus(Model):
    id: SourceId
    kind: Role
    state: HealthState
    cannot: tuple[CapabilityName, ...] | None = None
    """What this source cannot do that its kind can, when it is short of anything."""
    fix: str | None = None
    """For `sign_in_needed`: what to tell the owner to do to sign in again."""


class WorkItem(Model):
    """One event, one line, one exact call (A-9)."""

    event: EventHandle
    kind: EventKind
    subject: Handle | SourceId | None = None
    summary: str = Field(max_length=SUMMARY_MAX)
    next: NextStep


class StartRequest(ToolRequest):
    agent: str | None = Field(default=None, max_length=40)
    purpose: Literal["interactive", "scheduled"] = "interactive"
    resume: SessionHandle | None = None
    scheduled_day: str | None = Field(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$")
    """The local day a scheduled run was meant for, given by the wake adapter (R10)."""
    scheduled_dispatch: DispatchToken | None = None
    """The dispatch token supplied in a Chamberlain pass prompt. Copy it exactly."""
    full_index: bool = False
    """List the open cards and filing folders even if they are unchanged since earlier today."""


AskKind = Literal["reminder", "question"]


class OwnerAsk(Model):
    """An open action waiting for the owner."""

    action: ActionHandle
    card: CardHandle
    title: str = Field(max_length=ACTION_TITLE_MAX)
    """The ask itself, as written on the action."""
    ask: AskKind
    since: Timestamp


class OwnerPermission(Model):
    """The owner's standing permission for work outside Chamberlain."""

    grant: GrantHandle
    title: str = Field(max_length=GRANT_TITLE_MAX)
    owner_prompt: str | None = None
    """The owner's own instruction, confirmed in the viewer. Given whole to a scheduled pass."""
    card: CardHandle | None = None


class FilingFolder(Model):
    """One filing folder in a triage snapshot; the reply groups these per source."""

    source: SourceId
    line: str
    """`id | path`."""


class FolderGroup(Model):
    source: SourceId
    content: Content
    """One `id | path` line per filing folder of the source. The paths are remote text (E-7)."""


class TriageRule(Model):
    id: str
    version: int
    part: int
    parts: int
    text: str


class TriageIndex(Model):
    triage_rules: tuple[TriageRule, ...] | None = None
    more_rule_parts: int | None = Field(default=None, ge=0)
    open_cards: tuple[str, ...] | None = None
    """One `handle | title | goal | recognise` line per open card, newest update first."""
    more_cards: int | None = Field(default=None, ge=0)
    folders: tuple[FolderGroup, ...] | None = None
    more_folders: int | None = Field(default=None, ge=0)
    index_unchanged: str | None = None
    """Instead of the cards and folders: they match what an earlier session today was given."""


class StartResponse(TriageIndex):
    session: SessionHandle
    now: Timestamp
    sources: tuple[SourceStatus, ...] = ()
    """Only the sources that are not ok or cannot do everything their kind can."""
    ok_sources: tuple[SourceId, ...] = ()
    """The rest: ok and able to do everything their kind can (on a resumed session: ok)."""
    work: tuple[WorkItem, ...] = Field(default=(), max_length=START_WORK_ITEMS)
    more_work: int = Field(default=0, ge=0)
    housekeeping: tuple[Annotated[str, StringConstraints(max_length=SUMMARY_MAX)], ...] = Field(
        default=(), max_length=10
    )
    """What the harness did by itself just now, one line each, for the report: the owner's
    mail clean-up ("Clean-up moved 12 emails to Trash: ...")."""
    waiting_for_you: tuple[OwnerAsk, ...] | None = Field(default=None, max_length=OWNER_ASKS_MAX)
    """Open actions waiting for the owner, oldest first; None when there are none."""
    waiting_more: int = Field(default=0, ge=0)
    """Asks waiting beyond those listed; the latest report lists every one."""
    owner_permissions: tuple[OwnerPermission, ...] | None = None
    live_report: RunHandle | None = None
    """Not in a scheduled pass: the run whose report the owner reads now and you may rewrite."""
    live_report_text: ArtifactHandle | None = None
    """With `live_report`: the stored text of that report now; open it before rewriting it."""
    facts: ContentLine | None = None
    """How many lasting facts are on file and about whom (find, scope facts, reads them)."""
    restart_needed: str | None = Field(default=None, max_length=300)
    """Only when Chamberlain was updated after this tool server started: tell the owner that
    the configured agent's app (`tick.agent`) needs restarting."""


MailDecisionKind = Literal["linked", "handled", "dismissed"]
MailDisposition = Literal["pending", "linked", "handled", "dismissed", "legacy_handled"]


class MailDecision(Model):
    message: MessageHandle
    disposition: MailDecisionKind
    card: CardHandle | None = Field(
        default=None, description="Required when linked; links the message to it if not yet linked."
    )

    @model_validator(mode="after")
    def check_card(self) -> Self:
        if (self.disposition == "linked") != (self.card is not None):
            raise ValueError("A linked decision requires its card; omit card for other decisions.")
        return self


class NextRequest(ToolRequest):
    stage: StageName | None = Field(
        default=None,
        description=(
            "Only in a scheduled pass that names stages: work this stage's items. "
            "It tells you when the stage is complete."
        ),
    )
    scheduled_dispatch: DispatchToken | None = Field(
        default=None,
        description=(
            "Only for a later stage: the dispatch code from the pass prompt, used instead of "
            "session when you no longer have it. Chamberlain finds the session itself."
        ),
    )
    handled: tuple[EventHandle, ...] = Field(
        default=(),
        description=(
            "The `event` handle (evt_...) of each work item you have finished. Not message, "
            "card or stored-item handles: record mail in mail_decisions."
        ),
    )
    mail_decisions: tuple[MailDecision, ...] = Field(
        default=(),
        max_length=FIND_LIMIT_MAX,
        description="Record decisions for individual mail. Omit anything still pending.",
    )
    older_mail: tuple[EventHandle, ...] = Field(
        default=(),
        description=(
            "Events about older mail that the owner said yes to reading (also marks them handled). "
            "Never fill this without the owner's yes."
        ),
    )
    """An old-mail question handled without being listed here is a no (A-23)."""
    limit: int = Field(default=5, ge=1, le=NEXT_WORK_ITEMS_MAX)
    cursor: str | None = Field(default=None, description="Continue the mail triage index.")
    full_index: bool = Field(
        default=False,
        description="List the open cards and folders even if unchanged since earlier today.",
    )


class NextResponse(TriageIndex):
    work: tuple[WorkItem, ...] = Field(default=(), max_length=NEXT_WORK_ITEMS_MAX)
    remaining: int = Field(default=0, ge=0)
    session: SessionHandle | None = None
    """Only when the request named a dispatch code instead of a session."""
    stage: StageName | None = None
    stage_complete: bool | None = None
    """With a stage: true when it has nothing more to offer and nothing left undecided."""
    stage_note: str | None = Field(default=None, max_length=STAGE_NOTE_MAX)
    """With a stage: what to do next (continue, end the turn, or keep the report)."""
    digest: str | None = Field(default=None, max_length=DIGEST_MAX_CHARS)
    """Only on the first call of the report stage: what this pass did, from the store, so the
    report does not rest on your memory of a long chat."""


class GuideRequest(ToolRequest):
    id: str | None = Field(default=None, pattern=r"^[a-z0-9_.]{3,40}$")
    cursor: str | None = None


class GuideRule(Model):
    id: str
    version: int
    title: str = Field(max_length=60)
    text: str | None = None


class GuideResponse(Model):
    rules: tuple[GuideRule, ...] = ()


# --- find, open, keep, forget, card (memory) --------------------------------


class FindScope(StrEnum):
    CARDS = "cards"
    MAIL = "mail"
    CALENDAR = "calendar"
    CONTACTS = "contacts"
    STORED = "stored"
    GRANTS = "grants"
    OPERATIONS = "operations"
    FACTS = "facts"


class FindRequest(ToolRequest):
    scope: FindScope
    query: str | None = Field(default=None, max_length=200)
    state: Literal["open", "closed"] | None = Field(
        default=None, description="Card listings only. Defaults to open cards."
    )
    within: Handle | None = Field(
        default=None,
        description=(
            f"Search inside this one card, stored item or message (with query). {DATE_RANGE}"
        ),
    )
    source: SourceId | None = None
    since: Timestamp | None = None
    """Mail: without it the last 90 days are searched; give an earlier date to look further back.
    Facts: only those set or changed since."""
    until: Timestamp | None = None
    """A date alone (2026-12-07) means the start of that day for since, its end for until (UTC)."""
    unread: bool | None = None
    folder: FolderRole | None = None
    """Mail only: limit to the folder with this role (for example the inbox)."""
    pending_only: Literal[True] | None = Field(
        default=None,
        description="Mail triage only: use the pending-mail call offered by start or next.",
    )
    limit: int = Field(default=10, ge=1, le=FIND_LIMIT_MAX)
    cursor: str | None = None

    @model_validator(mode="after")
    def _card_state(self) -> Self:
        if self.state is not None and (self.scope is not FindScope.CARDS or self.within):
            raise ValueError("state is only for listing cards")
        return self

    @field_validator("since", "until", mode="before")
    @classmethod
    def _whole_day(cls, value: object, info: ValidationInfo) -> object:
        """A bare date is read as a whole day: asking by date is never worth a failed call."""
        if isinstance(value, str) and re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
            day = date.fromisoformat(value) + timedelta(days=info.field_name == "until")
            return datetime.combine(day, time(), UTC)
        return value


class Hit(Model):
    """A handle and one line. Never a body (T-8)."""

    handle: Handle
    kind: str
    when: Timestamp | None = None
    summary: str | None = Field(default=None, max_length=SUMMARY_MAX)
    content: ContentLine | None = None
    offset: int | None = Field(default=None, ge=0)
    suggested_card: CardHandle | None = None
    """Mail: an open card this message probably belongs to. A suggestion only."""
    disposition: MailDisposition | None = None
    """Mail: triage state when this message is known to the harness."""


class FindResponse(Model):
    hits: tuple[Hit, ...] = Field(default=(), max_length=FIND_LIMIT_MAX)


class NoteView(Model):
    handle: NoteHandle
    text: str = Field(max_length=NOTE_MAX)


class ActionView(Model):
    kind: Literal["action"] = "action"
    handle: ActionHandle
    card: CardHandle
    title: str = Field(max_length=ACTION_TITLE_MAX)
    state: Literal["open", "done", "dropped"]
    due_at: Timestamp | None = None
    snooze_until: Timestamp | None = None
    important: bool = False
    """An important appointment: the owner acknowledges each reminder in the viewer."""
    ask: AskKind | None = None
    """Waiting for the owner: a reminder to see, or a question to answer."""
    permission_grant: GrantHandle | None = None
    outcome: str | None = Field(default=None, max_length=OUTCOME_MAX)
    notes: tuple[NoteView, ...] = ()


class CardView(Model):
    kind: Literal["card"] = "card"
    handle: CardHandle
    title: str
    goal: str = ""
    position: str = ""
    rules: str = ""
    recognise: str = ""
    state: Literal["open", "closed"]
    version: int = Field(ge=1)
    over_cap: bool = False
    review_at: Timestamp | None = None
    outcome: str | None = Field(default=None, max_length=OUTCOME_MAX)
    actions: tuple[ActionView, ...] = ()
    context: ArtifactHandle | None = None
    """Notes carried over from the old system, still stored. Not part of the card's size."""
    complex: Literal["pending", "approved", "declined"] | None = None
    """The owner's decision on a larger limit. `approved` raises the caps (M-36)."""


class GrantView(Model):
    kind: Literal["grant"] = "grant"
    handle: GrantHandle
    grant_kind: GrantKind
    state: GrantState
    title: str = Field(max_length=GRANT_TITLE_MAX)
    summary: str = Field(default="", max_length=GRANT_SUMMARY_MAX)
    source: WriteSourceId
    requirement: Requirement
    content_sha256: Sha256
    card: CardHandle | None = None
    granted_at: Timestamp | None = None
    expires_at: Timestamp | None = None
    prompt: str | None = None
    """Work outside Chamberlain: the whole instruction. It counts only while state is active."""


class OperationView(Model):
    kind: Literal["operation"] = "operation"
    handle: OperationHandle
    intent_kind: IntentKind
    source: WriteSourceId
    state: OperationState
    grant: GrantHandle | None = None
    check: str | None = None
    """Set only when a confirmed write is not fully checked: what is wrong and what to do."""
    may_have_happened: bool = False
    error_code: ErrorCode | None = None
    result_ref: Handle | None = None
    """Handle of what the write produced (a saved draft, a created event)."""
    items_ok: int = 0
    items_failed: int = 0
    warnings: tuple[Annotated[str, StringConstraints(pattern=r"^[a-z_]{1,40}$")], ...] = ()
    """Harness-safe warning codes, for example `merged_existing_copy` (R7)."""
    settled_at: Timestamp | None = None
    recheck: (
        Annotated[
            str, StringConstraints(pattern=r"^(found|queued|missing)( \(looked in .{1,300}\))?$")
        ]
        | None
    ) = None
    """For an uncertain send: what the harness's one 24-hour look found and where it looked."""
    redo_of: OperationHandle | None = None
    """On a resend: the send it replaces."""
    redone_by: OperationHandle | None = None
    """On a send that was sent again: its resend."""


class EventView(Model):
    kind: Literal["event"] = "event"
    handle: EventHandle
    event_kind: EventKind
    subject: Handle | SourceId | None = None
    summary: str = Field(max_length=SUMMARY_MAX)
    state: EventState
    detected_at: Timestamp


class EvidenceView(Model):
    kind: Literal["evidence"] = "evidence"
    handle: EvidenceHandle
    text: str = Field(max_length=EVIDENCE_MAX)
    ref: Handle | None = None
    created_at: Timestamp


class ArtifactView(Model):
    kind: Literal["artifact"] = "artifact"
    handle: ArtifactHandle
    artifact_kind: Literal["mail_body", "attachment", "download", "import", "text"]
    media_type: str
    size: int = Field(ge=0)
    sha256: Sha256
    state: Literal["live", "released", "deleted"]
    reason: str = Field(max_length=REASON_MAX)
    owners: tuple[Handle, ...] = ()
    expires_at: Timestamp | None = None


class MessageView(Model):
    """Flags and times only; everything a sender wrote is in `content` (E-7)."""

    kind: Literal["message"] = "message"
    handle: MessageHandle
    source: SourceId
    folder_role: Literal["inbox", "sent", "drafts", "trash", "junk", "archive", "other"]
    when: Timestamp
    unread: bool
    attachment_count: int = Field(default=0, ge=0)
    raw_sha256: Sha256 | None = None
    cards: tuple[CardHandle, ...] = ()


class CalendarEventView(Model):
    kind: Literal["calendar_event"] = "calendar_event"
    handle: CalendarEventHandle
    source: SourceId
    start: Timestamp
    end: Timestamp
    all_day: bool = False
    status: Literal["confirmed", "tentative", "cancelled"]
    etag: str
    attendee_count: int = Field(default=0, ge=0)
    my_response: Literal["needs_action", "accepted", "tentative", "declined"] | None = None
    """Set when someone else invited this calendar's owner; the owner's answer so far."""
    repeats: Literal["occurrence", "series"] | None = None
    """`occurrence`: one date of a repeating event. `series`: the repeating event itself."""
    series: CalendarEventHandle | None = None
    """On an occurrence, the handle of its series: change or cancel every date through it."""


class ContactView(Model):
    kind: Literal["contact"] = "contact"
    handle: ContactHandle
    source: SourceId


View = Annotated[
    CardView
    | ActionView
    | GrantView
    | OperationView
    | EventView
    | EvidenceView
    | ArtifactView
    | MessageView
    | CalendarEventView
    | ContactView,
    Field(discriminator="kind"),
]


class AttachmentInfo(Model):
    id: str = Field(pattern=_ATTACHMENT_ID)
    media_type: str
    size: int = Field(ge=0)
    content: ContentLine
    """The file name, which the sender chose (E-7)."""


class Range(Model):
    offset: int = Field(ge=0)
    length: int = Field(ge=0)
    total: int = Field(ge=0)


class Lease(Model):
    path: str
    expires_at: Timestamp


class OpenPart(StrEnum):
    SUMMARY = "summary"
    BODY = "body"
    HEADERS = "headers"
    ATTACHMENTS = "attachments"
    FILE = "file"


class OpenRequest(ToolRequest):
    handle: Handle
    part: OpenPart = OpenPart.SUMMARY
    attachment: str | None = Field(default=None, pattern=_ATTACHMENT_ID)
    """With a message handle and `part: body`: read this attachment's text instead."""
    offset: int = Field(default=0, ge=0)
    length: int = Field(default=PAGE_CHARS, ge=1, le=PAGE_CHARS)
    lease: bool = False


class TextInfo(Model):
    """What the harness knows about text it pulled out of an attachment.

    Numbers and flags only, so it can never carry remote text (E-7, E-8).
    """

    format: Literal["pdf", "docx", "text"]
    pages: int | None = Field(default=None, ge=0)
    """PDF only: pages in the file."""
    pages_read: int | None = Field(default=None, ge=0)
    pages_without_text: tuple[int, ...] = Field(default=(), max_length=20)
    """PDF only: page numbers (from 1) with no text layer, for example a scan."""
    cut_short: bool = False
    """True when a page, size or character limit stopped the reading early."""


class CardLink(Model):
    handle: MessageHandle | CalendarEventHandle
    kind: Literal["message", "calendar_event"]
    content: ContentLine | None = None
    """One line: the time, then the sender and subject of a message or the title of an event.
    Missing when the source could not be read just now."""


class CardUpkeep(Model):
    """What a rotation decision needs besides the card: how fresh it is and what came since."""

    checked_at: Timestamp
    """When the card was last checked: written to, or kept by a rotation decision."""
    changed_at: Timestamp
    """When its content, actions or links last changed."""
    mail_since_check: int = Field(ge=0)
    """Messages linked to the card since `checked_at`."""


class OpenResponse(Model):
    handle: Handle
    view: View
    content: Content | None = None
    range: Range | None = None
    text_info: TextInfo | None = None
    attachments: tuple[AttachmentInfo, ...] = ()
    lease: Lease | None = None
    linked_items: tuple[CardLink, ...] | None = None
    upkeep: CardUpkeep | None = None
    """For a card with a rotation decision waiting: how fresh it is and what came since."""


class KeepKind(StrEnum):
    NOTE = "note"
    EVIDENCE = "evidence"
    ARTIFACT = "artifact"
    LABEL = "label"
    """The owner is a calendar event; the text is its category and, after a bar, a short title."""
    FACT = "fact"
    """A lasting fact: `subject` and `field` name it, the text is its value; no owner."""
    PAIR = "pair"
    """A decision about two calendar events: `owner` and `from_handle`, text `same` or
    `no_clash`, `reason` why. Undo with `forget` of one event, `owner` the other."""
    REQUEST = "request"
    """A bug report or feature request about Chamberlain: `subject` its title, `text` the
    report. Saved as a private file (`memory/feedback.py`); no owner."""


class KeepRequest(ToolRequest):
    kind: KeepKind = Field(
        description=(
            "request: a bug or feature request about Chamberlain itself; subject is a short "
            "title, text the report, and the same subject adds to it. The owner may submit it "
            "publicly: give full detail, but name mail and people by handle only. Never post it "
            "yourself."
        )
    )
    owner: Handle | None = Field(default=None, description="Not for a fact or request.")
    reason: str | None = Field(
        default=None,
        min_length=1,
        max_length=REASON_MAX,
        description="One line on why this is kept. Every kind but fact and request needs it.",
    )
    subject: str | None = None
    field: str | None = None
    text: str | None = Field(default=None, max_length=PAGE_CHARS)
    from_handle: Handle | None = None
    attachment: str | None = Field(default=None, pattern=_ATTACHMENT_ID)
    import_path: str | None = Field(default=None, max_length=1000)
    filename: FileName | None = None
    media_type: str | None = Field(default=None, max_length=100)
    expires_in_hours: int | None = Field(default=None, ge=1)

    @model_validator(mode="after")
    def _one_source(self) -> Self:
        if self.kind is KeepKind.FACT:
            if self.text is None or not self.subject or not self.field:
                raise ValueError("a fact needs subject, field and text (its value)")
            if self.from_handle is not None or self.import_path is not None:
                raise ValueError("a fact is given as text")
            return self
        if self.kind is KeepKind.REQUEST:
            title = " ".join((self.subject or "").split())
            if not title:
                raise ValueError("subject is needed: a short title for the request")
            if len(title) > CARD_TITLE_MAX:
                raise ValueError(f"subject is a short title: at most {CARD_TITLE_MAX} characters")
            if not (self.text or "").strip():
                raise ValueError("text is needed: the report, written out")
            if self.from_handle is not None or self.import_path is not None:
                raise ValueError("text is the only way to give a request: write the report there")
            return self
        if self.owner is None:
            raise ValueError(
                "owner is needed: the handle this is kept under (subject is only for a fact)"
            )
        if self.reason is None:
            raise ValueError("reason is needed: one line on why it is kept")
        if self.subject is not None or self.field is not None:
            raise ValueError("subject and field are only for kind fact and request")
        if self.kind is KeepKind.PAIR:
            if self.text not in ("same", "no_clash") or self.from_handle is None:
                raise ValueError(
                    "a pair needs from_handle (the other event), text same or no_clash"
                )
            return self
        given = [v for v in (self.text, self.from_handle, self.import_path) if v is not None]
        if len(given) != 1:
            raise ValueError("text, from_handle and import_path: give exactly one")
        if self.kind in (KeepKind.NOTE, KeepKind.LABEL, KeepKind.EVIDENCE) and self.text is None:
            raise ValueError(f"{self.kind.value} is given as text")
        if self.attachment is not None and self.from_handle is None:
            raise ValueError("attachment names a part of from_handle")
        return self


class KeepResponse(Model):
    handle: Handle | None = None
    """Left out for a request, which has `path`."""
    kind: KeepKind
    path: str | None = Field(default=None, pattern=r"^requests/[a-z0-9-]+\.md$")
    """A request only: where it was saved, relative to the data root."""
    size: int | None = Field(default=None, ge=0)
    sha256: Sha256 | None = None
    """Both are left out for a fact and a request."""
    expires_at: Timestamp | None = None
    change: Literal["added", "replaced", "appended"] | None = None
    """A fact: whether the subject and field were new. A request: new file, or appended."""


class ForgetRequest(ToolRequest):
    handle: Handle
    owner: Handle | None = None


class ForgetResponse(Model):
    handle: Handle
    released: bool
    deleted: bool
    remaining_owners: int = Field(default=0, ge=0)


class CardOp(StrEnum):
    CREATE = "create"
    UPDATE = "update"
    CLOSE = "close"
    REOPEN = "reopen"
    LINK = "link"
    UNLINK = "unlink"
    ADD_ACTION = "add_action"
    UPDATE_ACTION = "update_action"
    REVIEW_ACTION = "review_action"
    """After reviewing an open action, extend the life of the artifacts it still holds."""
    FINISH_ACTION = "finish_action"
    MOVE_ACTION = "move_action"
    """Move an open action to another open card (card), keeping its handle, dates and notes."""
    CHECK = "check"
    """Rotation decision to keep a card as it is: card, and the one-line reason in outcome."""


class CardFields(Model):
    """Replaces the named fields; there is no append (T-12, M-14)."""

    title: str | None = Field(default=None, min_length=1)
    goal: str | None = None
    position: str | None = None
    """A normal card holds 1,500 characters here; only an approved complex card may use more."""
    rules: str | None = None
    recognise: str | None = Field(
        default=None,
        description=(
            "Who and what identifies this matter: people, organisations, reference numbers, "
            "topics. Used to recognise new mail."
        ),
    )
    review_at: Timestamp | None = Field(
        default=None,
        description="Not used: cards are checked in rotation, not on a date.",
    )


ASK_TEXT = (
    "An ask for the owner, shown in Needs you. reminder: something the owner should know or do, "
    "such as pay, sign or go somewhere; they press OK, seen. Mentioning it only in the report is "
    "not enough. question: information only the owner has; they type an answer. When someone "
    "expects a reply, even one that needs the owner's decision, propose your best draft as "
    "mail.send with hold_for_owner instead of either; the owner edits it. The title is the ask "
    "itself, specific enough to act on without opening anything, for example: Sam (landlord, "
    "27 Nov 14:08) asks which day the boiler engineer can come in. The owner's answer or OK "
    "becomes the outcome. null on update_action: no longer for the owner."
)


class ActionFields(Model):
    permission_grant: GrantHandle | None = Field(
        default=None, description="On add_action, suggest removing this standing permission."
    )
    title: str | None = Field(default=None, min_length=1, max_length=ACTION_TITLE_MAX)
    due_at: Timestamp | None = None
    snooze_until: Timestamp | None = Field(
        default=None,
        description="When it comes back to you. An action of your own with neither date comes "
        "back in 3 days.",
    )
    important: bool | None = None
    """Mark an appointment reminder important (you decide, from the card's rules and context);
    due_at is the appointment's start and snooze_until when this reminder surfaces."""
    ask: AskKind | None = Field(default=None, description=ASK_TEXT)


_NEEDS_CARD = frozenset(
    {
        CardOp.UPDATE,
        CardOp.CLOSE,
        CardOp.REOPEN,
        CardOp.LINK,
        CardOp.UNLINK,
        CardOp.ADD_ACTION,
        CardOp.MOVE_ACTION,
        CardOp.CHECK,
    }
)
_NEEDS_REF = frozenset({CardOp.LINK, CardOp.UNLINK})
_NEEDS_ACTION = frozenset(
    {CardOp.UPDATE_ACTION, CardOp.REVIEW_ACTION, CardOp.FINISH_ACTION, CardOp.MOVE_ACTION}
)
_NEEDS_OUTCOME = frozenset({CardOp.CLOSE, CardOp.FINISH_ACTION, CardOp.CHECK})


class CardRequest(ToolRequest):
    op: CardOp
    card: CardHandle | None = None
    ref: MessageHandle | CalendarEventHandle | None = Field(
        default=None, description="The message or calendar event to link or unlink."
    )
    action: ActionHandle | None = None
    expected_version: int | None = Field(default=None, ge=1)
    fields: CardFields | None = None
    action_fields: ActionFields | None = None
    outcome: str | None = Field(
        default=None,
        min_length=1,
        max_length=OUTCOME_MAX,
        description=(
            "close and finish_action: the outcome line. check: why the card stays as it is, "
            "in one line."
        ),
    )
    complex_reason: str | None = Field(
        default=None,
        min_length=1,
        max_length=COMPLEX_REASON_MAX,
        description=(
            "With op update and no fields: ask the owner for a larger limit on a genuinely "
            "demanding card. Give a short reason. Nothing changes until the owner agrees."
        ),
    )

    @model_validator(mode="after")
    def _shape(self) -> Self:
        if (
            self.action_fields is not None
            and self.action_fields.permission_grant is not None
            and self.op is not CardOp.ADD_ACTION
        ):
            raise ValueError("permission_grant goes with add_action")
        if self.complex_reason is not None and (self.op is not CardOp.UPDATE or self.fields):
            raise ValueError("complex_reason goes with op update and no fields")
        if self.op in _NEEDS_CARD and self.card is None:
            raise ValueError(f"{self.op.value} needs card")
        if self.op in _NEEDS_REF and self.ref is None:
            raise ValueError(f"{self.op.value} needs the message or calendar event handle in ref")
        if self.op not in _NEEDS_REF and self.ref is not None:
            raise ValueError("ref is only used by link and unlink")
        if self.op in _NEEDS_ACTION and self.action is None:
            raise ValueError(f"{self.op.value} needs action")
        if self.op in _NEEDS_OUTCOME and self.outcome is None:
            raise ValueError(f"{self.op.value} needs outcome")
        if self.op is CardOp.CREATE and (self.fields is None or self.fields.title is None):
            raise ValueError("create needs fields.title")
        if self.op is CardOp.ADD_ACTION:
            action = self.action_fields
            if action is None or (action.title is None and action.permission_grant is None):
                raise ValueError("add_action needs action_fields.title or permission_grant")
            if action.permission_grant is not None and (
                action.due_at is not None
                or action.snooze_until is not None
                or action.important
                or ("ask" in action.model_fields_set and action.ask != "question")
            ):
                raise ValueError("A permission suggestion is an undated decision for the owner")
        return self


CardChange = Literal[
    "title",
    "goal",
    "position",
    "rules",
    "recognise",
    "state",
    "review_at",
    "outcome",
    "actions",
    "links",
    "complex",
    "checked",
]


class CardAck(Model):
    """What a card write returns about the card: not the card. `open` shows it whole."""

    handle: CardHandle
    version: int = Field(ge=1)
    changed: tuple[CardChange, ...] | None = None
    """Fields that now differ (`title`, `goal`, `position`, `rules`, `recognise`, `review_at`,
    `state`, `outcome`), plus `actions` or `links` when those changed."""
    over_cap: Literal[True] | None = None
    """Present only when the card is over its size limit."""


class ActionAck(Model):
    handle: ActionHandle
    state: Literal["open", "done", "dropped"]
    due_at: Timestamp | None = None
    snooze_until: Timestamp | None = None


class CardResponse(Model):
    card: CardAck
    action: ActionAck | None = None
    """The action the op added, changed, finished or moved."""


# --- propose, do, reconcile (writes) ----------------------------------------


class ProposeRequest(ToolRequest):
    intent: WriteIntent | None = None
    standing: StandingScope | None = Field(
        default=None,
        description=(
            "Work outside these tools: source outside:owner, intent_kinds [outside.action], "
            "title, prompt (your draft of the owner's instruction; theirs to edit), card "
            "(optional). mail.send: recipients or recipient_domains, max_per_day."
        ),
    )
    redo_of: OperationHandle | None = None
    """Send an uncertain send again after the harness reported it missing (W-38)."""
    replaces: OperationHandle | None = Field(
        default=None,
        description="With a mail.send intent: amend this held send, as the owner's edit does.",
    )
    card: CardHandle | None = None
    hold_for_owner: bool = Field(
        default=False,
        description="Hold mail.send for the owner even when a standing permission covers it.",
    )
    action: ActionHandle | None = Field(
        default=None,
        description=(
            "A reply drafted for the owner's approval: the open action for the owner that asks "
            "them to approve it, titled 'Approve the reply to <who>: <one-line gist>'. The exact "
            "mail.send then waits for their confirmation in the viewer, and Chamberlain sends it "
            "once confirmed and finishes the action."
        ),
    )

    @model_validator(mode="before")
    @classmethod
    def _nothing_outside(cls, data: object) -> object:
        match data:
            case {"intent": {"kind": IntentKind.OUTSIDE_ACTION}}:
                raise ChamberlainError(
                    ErrorCode.REQUEST_INVALID, OUTSIDE_NOT_HERE, fix=OUTSIDE_FIX, field="intent"
                )
            case _:
                return data

    @model_validator(mode="after")
    def _one_mode(self) -> Self:
        modes = [v for v in (self.intent, self.standing, self.redo_of) if v is not None]
        if len(modes) != 1:
            hint = (
                ". To change a held send, propose the new mail.send with replaces: its op_ handle"
                if self.redo_of is not None
                else ""
            )
            raise ValueError(f"give exactly one of intent, standing or redo_of{hint}")
        if (self.action or self.replaces) is not None and self.intent is None:
            raise ValueError("action and replaces go with intent")
        if self.hold_for_owner and not isinstance(self.intent, MailSend):
            raise ValueError("hold_for_owner goes with mail.send")
        return self


class ProposeResponse(Model):
    operation: OperationHandle | None = None
    grant: GrantHandle | None = None
    state: OperationState | GrantState
    requirement: Requirement
    ready: bool
    content_sha256: Sha256
    preview: Content
    card_rules: str | None = None
    """mail.send: the linked card's rules. Check the draft against them."""
    permission: str | None = None
    """mail.send: the standing permission that covers it, or that none does."""
    opened_in_viewer: bool = False
    """The viewer was opened on this grant for the owner's click (a reply held in a chat)."""
    owner_card: GrantHandle | None = None
    """The draft awaiting approval in the viewer's Needs you section."""
    title: str | None = Field(default=None, max_length=ACTION_TITLE_MAX)
    """With owner_card: the title of the owner action it answers, the readable name of the draft."""


class DoRequest(ToolRequest):
    operation: OperationHandle


class DoResponse(Model):
    operation: OperationView


class ReconcileRequest(ToolRequest):
    operation: OperationHandle
    happened: Literal[True] | None = None
    """Say it happened, with `evidence` you recorded. Never say it did not."""
    evidence: EvidenceHandle | None = None

    @model_validator(mode="after")
    def _both_or_neither(self) -> Self:
        if (self.happened is None) != (self.evidence is None):
            raise ValueError("happened and evidence go together")
        return self


class ReconcileResponse(Model):
    operation: OperationView
    changed: bool


# --- doctor (app) -----------------------------------------------------------


class DoctorCheck(StrEnum):
    ALL = "all"
    SOURCES = "sources"
    STORAGE = "storage"
    GUIDANCE = "guidance"
    AUDIT = "audit"
    SCHEMA = "schema"
    ACCESS = "access"


class DoctorRequest(ToolRequest):
    check: DoctorCheck = DoctorCheck.ALL
    metrics: bool = False


class CheckResult(Model):
    id: str = Field(pattern=r"^[a-z0-9_.]{3,40}$")
    status: Literal["ok", "warn", "fail"]
    summary: str = Field(max_length=SUMMARY_MAX)
    fix: str | None = Field(default=None, max_length=FIX_MAX)


class Metrics(Model):
    """The fixed keys of the metrics reply."""

    open_cards: int = 0
    open_card_chars_avg: int = 0
    open_card_chars_max: int = 0
    evidence_rows: int = 0
    evidence_per_open_card: float = 0.0
    artifacts_live: int = 0
    artifact_bytes: int = 0
    artifacts_without_owner: int = 0
    orphans_quarantined: int = 0
    db_bytes: int = 0
    viewer_browser_bytes: int = 0
    data_root_bytes: int = 0
    largest_reply_chars_7d: int = 0
    guidance_total_chars: int = 0
    uncertain_operations: int = 0
    grants_active: int = 0
    grants_awaiting_human: int = 0


class StoredBytesHistory(Model):
    """Stored bytes at the 4, 12 and 26 week targets; null until the history reaches them."""

    weeks_recorded: int = 0
    week_4: int | None = None
    week_12: int | None = None
    week_26: int | None = None


class DoctorResponse(Model):
    checks: tuple[CheckResult, ...] = ()
    metrics: Metrics | None = None
    stored_bytes_history: StoredBytesHistory | None = None
