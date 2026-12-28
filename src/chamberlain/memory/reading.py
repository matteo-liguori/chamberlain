"""The `open` tool: one handle, one bounded view or range.

Default is the minimal record view; more is an explicit
`part`. Text written by others goes only into `content` (E-7).
"""

from functools import partial

from chamberlain.app.context import Context, Result
from chamberlain.attention import repo as attention_repo
from chamberlain.domain.artifacts import REPORT_OUTLINE_FILENAME, ArtifactKind
from chamberlain.domain.canonical import sha256_bytes
from chamberlain.domain.events import EventKind
from chamberlain.domain.handles import HandleKind, handle_kind
from chamberlain.domain.mail import AttachmentBytes, FolderRole, Message
from chamberlain.domain.recurrence import describe
from chamberlain.domain.text import shorten
from chamberlain.domain.timefmt import parse, ts
from chamberlain.limits import ATTACHMENT_TEXT_MAX_BYTES, CARD_LINK_LABEL_MAX
from chamberlain.memory import attachment_text, refs, repo, rotation
from chamberlain.memory.cards import CardService
from chamberlain.memory.retrieval import one_line
from chamberlain.ports.mail import MailPort
from chamberlain.review.rounds import brief
from chamberlain.runs import repo as runs_repo
from chamberlain.runs.compose import Outline, outline_body
from chamberlain.schema.envelope import Content, ContentKind, ContentLine
from chamberlain.schema.errors import ChamberlainError, ErrorCode
from chamberlain.schema.tools import (
    ArtifactView,
    AttachmentInfo,
    CalendarEventView,
    CardLink,
    ContactView,
    EventView,
    EvidenceView,
    GrantView,
    Lease,
    MessageView,
    OpenPart,
    OpenRequest,
    OpenResponse,
    Range,
)
from chamberlain.writes import repo as writes_repo
from chamberlain.writes.core import Engine

_ATTACHMENTS_SHOWN = 10
_CARD_LINKS_SHOWN = 10
_TEXT_TYPES = ("text/", "application/json", "application/xml")


def open_handle(ctx: Context, request: OpenRequest) -> Result:
    kind = handle_kind(request.handle)
    if request.attachment is not None and kind is not HandleKind.MESSAGE:
        raise ChamberlainError(
            ErrorCode.REQUEST_WRONG_KIND,
            "Only a message handle has attachments to read.",
            fix="Open the message with attachment set to one of its attachment ids.",
            field="attachment",
        )
    match kind:
        case HandleKind.CARD:
            return Result(_card(ctx, request))
        case HandleKind.ACTION:
            service = CardService(ctx.db, ctx.clock)
            row = repo.get_action(ctx.db, request.handle)
            if row is None:
                raise _unknown()
            return Result(OpenResponse(handle=request.handle, view=service.action_view(row)))
        case HandleKind.EVIDENCE:
            return Result(_evidence(ctx, request.handle))
        case HandleKind.ARTIFACT:
            return _artifact(ctx, request)
        case HandleKind.GRANT:
            return Result(_grant(ctx, request.handle))
        case HandleKind.OPERATION:
            return Result(_operation(ctx, request.handle))
        case HandleKind.EVENT:
            return Result(_event(ctx, request))
        case HandleKind.MESSAGE:
            return Result(_message(ctx, request))
        case HandleKind.CALENDAR_EVENT:
            return Result(_calendar_event(ctx, request))
        case HandleKind.CONTACT:
            return Result(_contact(ctx, request))
        case HandleKind.FACT:
            raise ChamberlainError(
                ErrorCode.REQUEST_WRONG_KIND,
                "A fact is read in the find listing.",
                fix="Search with find, scope facts.",
                field="handle",
            )
        case HandleKind.RUN:
            raise ChamberlainError(
                ErrorCode.REQUEST_WRONG_KIND,
                "A run has no view of its own.",
                fix="Its report text is the artifact named live_report_text in the start reply: "
                "open that.",
                field="handle",
            )
        case HandleKind.NOTE | HandleKind.SESSION:
            raise ChamberlainError(
                ErrorCode.REQUEST_WRONG_KIND,
                "That handle has no view of its own.",
                fix="Open the card that holds it.",
                field="handle",
            )


def _unknown() -> ChamberlainError:
    return ChamberlainError(ErrorCode.REQUEST_UNKNOWN_HANDLE, "No such item.")


def _card(ctx: Context, request: OpenRequest) -> OpenResponse:
    card = CardService(ctx.db, ctx.clock).view(request.handle)
    rows, total = repo.card_links_page(
        ctx.db, card.handle, request.offset, min(request.length, _CARD_LINKS_SHOWN)
    )
    links = tuple(
        CardLink(handle=row["handle"], kind=row["kind"], content=_link_line(ctx, row["handle"]))
        for row in rows
    )
    return OpenResponse(
        handle=card.handle,
        view=card,
        linked_items=links if total else None,
        range=Range(offset=request.offset, length=len(links), total=total) if total else None,
        upkeep=rotation.card_upkeep(ctx.db, card.handle)
        if attention_repo.rotation_pending(ctx.db, card.handle)
        else None,
    )


def _link_line(ctx: Context, handle: str) -> ContentLine | None:
    """One line for a linked item: when, then who and what. None if the source cannot say."""
    try:
        source, locator = refs.locate(ctx.db, handle)
        if handle.startswith("msg_"):
            message = ctx.sources.mail_port(source).resolve(source, locator)
            when, text = message.date, f"{message.sender.address}: {message.subject}"
        else:
            event = ctx.sources.calendar_port(source).read(source, locator)
            when, text = event.fields.start, event.fields.title
    except Exception:
        return None
    line = f"{when:%Y-%m-%d %H:%M} | " + " ".join(text.split())
    kind = ContentKind.MAIL_LINE if handle.startswith("msg_") else ContentKind.CALENDAR_LINE
    return one_line(shorten(line, CARD_LINK_LABEL_MAX), kind, handle)


def _page(text: str, request: OpenRequest, kind: ContentKind) -> tuple[Content, Range]:
    """One bounded range of `text` (M-18)."""
    total = len(text)
    chunk = text[request.offset : request.offset + request.length]
    content = Content(
        origin=request.handle,
        kind=kind,
        text=chunk,
        truncated=request.offset + len(chunk) < total,
    )
    return content, Range(offset=request.offset, length=len(chunk), total=total)


def _evidence(ctx: Context, handle: str) -> OpenResponse:
    row = repo.get_evidence(ctx.db, handle)
    if row is None:
        raise _unknown()
    view = EvidenceView(
        handle=handle,
        text=str(row["text"]),
        ref=repo.opt(row, "ref"),
        created_at=parse(str(row["created_at"])),
    )
    return OpenResponse(handle=handle, view=view)


def _artifact(ctx: Context, request: OpenRequest) -> Result:
    store = ctx.services.artifacts
    row = repo.get(ctx.db, "artifacts", request.handle)
    if row is None:
        raise _unknown()
    owners = tuple(str(o["owner"]) for o in repo.artifact_owners(ctx.db, request.handle))
    state = str(row["state"])
    view = ArtifactView(
        handle=request.handle,
        artifact_kind=ArtifactKind(str(row["kind"])).value,
        media_type=str(row["media_type"]),
        size=int(row["size"]),
        sha256=str(row["sha256"]),
        state="live" if state == "live" else ("released" if state == "released" else "deleted"),
        reason=str(row["reason"]),
        owners=owners,
        expires_at=parse(str(row["expires_at"])),
    )
    if request.part is OpenPart.FILE and request.lease:
        leased = store.lease(request.handle)
        return Result(
            OpenResponse(
                handle=request.handle,
                view=view,
                lease=Lease(path=leased.path, expires_at=parse(leased.expires_at)),
            )
        )
    if request.part is not OpenPart.BODY:
        return Result(OpenResponse(handle=request.handle, view=view))
    media = str(row["media_type"])
    kind = str(row["kind"])
    if kind == "attachment" and state == "live":
        data = store.read_bytes(request.handle)
        if attachment_text.readable(media, data):
            return Result(_attachment_page(request, view, attachment_text.extract(media, data)))
    if kind not in ("mail_body", "text") and not media.startswith(_TEXT_TYPES):
        raise ChamberlainError(
            ErrorCode.REQUEST_WRONG_KIND,
            "That stored item is a file, not text.",
            fix="Open it with part file and lease true to get a file path.",
            field="part",
        )
    text = store.read_bytes(request.handle).decode("utf-8", errors="replace")
    if row["filename"] == REPORT_OUTLINE_FILENAME:
        for owner in owners:
            if handle_kind(owner) is HandleKind.RUN:
                return _outline_page(
                    ctx, request, view, owner, outline_body(ctx, owner, request.handle, text)
                )
    content_kind = {
        "mail_body": ContentKind.MAIL_BODY,
        "attachment": ContentKind.ATTACHMENT_TEXT,
    }.get(kind, ContentKind.STORED_TEXT)
    content, window = _page(text, request, content_kind)
    return Result(OpenResponse(handle=request.handle, view=view, content=content, range=window))


def _outline_page(
    ctx: Context, request: OpenRequest, view: ArtifactView, owner: str, outline: Outline
) -> Result:
    end = request.offset + request.length
    for line in outline.concerns:
        if request.offset < line.start < end < line.end:
            request = request.model_copy(update={"length": line.start - request.offset})
            break
    content, window = _page(outline.text, request, ContentKind.STORED_TEXT)
    findings = tuple(
        line.finding
        for line in outline.concerns
        if window.offset <= line.start and line.end <= window.offset + window.length
    )
    on_reply = (
        partial(runs_repo.record_review_offers, ctx.db, owner, ctx.session, findings)
        if findings and ctx.session is not None
        else None
    )
    return Result(
        OpenResponse(handle=request.handle, view=view, content=content, range=window),
        on_reply=on_reply,
    )


def _attachment_page(
    request: OpenRequest, view: ArtifactView | MessageView, found: attachment_text.Extracted
) -> OpenResponse:
    content, window = _page(found.text, request, ContentKind.ATTACHMENT_TEXT)
    return OpenResponse(
        handle=request.handle, view=view, content=content, range=window, text_info=found.info
    )


def _grant(ctx: Context, handle: str) -> OpenResponse:
    row = writes_repo.get_grant(ctx.db, handle)
    if row is None:
        raise _unknown()
    view = GrantView(
        handle=handle,
        grant_kind=row.kind,
        state=row.state,
        title=row.title[:80],
        summary=row.summary[:300],
        source=row.source_id,
        requirement=row.requirement,
        content_sha256=row.content_sha256,
        card=row.card,
        granted_at=row.granted_at,
        expires_at=row.expires_at,
        prompt=None if row.scope is None else row.scope.outside_prompt(row.granted_at),
    )
    return OpenResponse(handle=handle, view=view)


def _operation(ctx: Context, handle: str) -> OpenResponse:
    row = writes_repo.get_operation(ctx.db, handle)
    if row is None:
        raise _unknown()
    return OpenResponse(handle=handle, view=Engine(ctx).view(row))


def _event(ctx: Context, request: OpenRequest) -> OpenResponse:
    handle = request.handle
    row = attention_repo.get_event(ctx.db, handle)
    if row is None:
        raise _unknown()
    view = EventView(
        handle=handle,
        event_kind=row.kind,
        subject=row.subject,
        summary=row.summary[:160],
        state=row.state,
        detected_at=parse(row.detected_at),
    )
    if row.kind is EventKind.HARNESS_REVIEW and request.part is OpenPart.BODY:
        content, window = _page(brief(ctx), request, ContentKind.STORED_TEXT)
        return OpenResponse(handle=handle, view=view, content=content, range=window)
    if row.kind is EventKind.GRANT_TIDY_DUE and request.part is OpenPart.BODY:
        lines = [
            f"{p.title} ({p.grant}): {p.uses} uses"
            + (f", on {p.card}" if p.card else "")
            + (", already waiting for the owner" if p.already_suggested else "")
            for p in row.attrs.permissions or ()
        ]
        content, window = _page("\n".join(lines), request, ContentKind.STORED_TEXT)
        return OpenResponse(handle=handle, view=view, content=content, range=window)
    return OpenResponse(handle=handle, view=view)


def _header_text(message: Message) -> str:
    def names(items: tuple[object, ...]) -> str:
        return ", ".join(str(getattr(item, "address", "")) for item in items)

    lines = [
        f"From: {message.sender.address}",
        f"To: {names(message.to)}",
        f"Cc: {names(message.cc)}",
        f"Subject: {message.subject}",
        f"Date: {ts(message.date)}",
        f"Message-ID: {message.internet_message_id}",
    ]
    if message.in_reply_to:
        lines.append(f"In-Reply-To: {message.in_reply_to}")
    if message.references:
        lines.append(f"References: {' '.join(message.references)}")
    return "\n".join(lines)


def fetch_message(ctx: Context, handle: str) -> tuple[MailPort, str, str, Message]:
    """The port, source, locator and live message behind a `msg_` handle. Reading never marks it
    read."""
    source, locator = refs.locate(ctx.db, handle)
    port = ctx.sources.mail_port(source)
    return port, source, locator, port.read(source, locator)


def _message(ctx: Context, request: OpenRequest) -> OpenResponse:
    port, source, locator, message = fetch_message(ctx, request.handle)
    role = FolderRole.OTHER
    for folder in port.folders(source):
        if folder.id == message.folder_id:
            role = folder.role
    view = MessageView(
        handle=request.handle,
        source=source,
        folder_role=role.value,
        when=message.date,
        unread=message.unread,
        attachment_count=len(message.attachments),
        raw_sha256=message.raw_sha256,
        cards=tuple(repo.cards_for_ref(ctx.db, request.handle)),
    )
    if request.attachment is not None:
        if request.part is not OpenPart.BODY:
            raise ChamberlainError(
                ErrorCode.REQUEST_INVALID,
                "An attachment's text is read with part body.",
                fix="Add part body to read its text. For the file itself, keep it as an artifact "
                "(keep from_handle and attachment), then open that with part file and lease true.",
                field="part",
            )
        return _attachment_page(
            request, view, _attachment_text(port, source, locator, message, request)
        )
    if request.part is OpenPart.BODY:
        content, window = _page(message.body_text, request, ContentKind.MAIL_BODY)
        return OpenResponse(handle=request.handle, view=view, content=content, range=window)
    if request.part is OpenPart.HEADERS:
        content, window = _page(_header_text(message), request, ContentKind.MAIL_HEADERS)
        return OpenResponse(handle=request.handle, view=view, content=content, range=window)
    if request.part is OpenPart.ATTACHMENTS:
        infos = tuple(
            AttachmentInfo(
                id=meta.id,
                media_type=meta.media_type,
                size=meta.size,
                content=one_line(meta.filename, ContentKind.ATTACHMENT_NAME, request.handle),
            )
            for meta in message.attachments[:_ATTACHMENTS_SHOWN]
        )
        return OpenResponse(handle=request.handle, view=view, attachments=infos)
    return OpenResponse(handle=request.handle, view=view)


def _attachment_text(
    port: MailPort, source: str, locator: str, message: Message, request: OpenRequest
) -> attachment_text.Extracted:
    """The text of one attachment, read live and held in memory only (T-9a)."""
    meta = next((m for m in message.attachments if m.id == request.attachment), None)
    if meta is None:
        raise ChamberlainError(
            ErrorCode.REQUEST_UNKNOWN_HANDLE,
            "That message has no attachment with that id.",
            fix="Open the message with part attachments to see the ids.",
            field="attachment",
        )
    if meta.size > ATTACHMENT_TEXT_MAX_BYTES:
        raise ChamberlainError(
            ErrorCode.REQUEST_TOO_LARGE,
            "That attachment is too large to read as text.",
            fix="Keep it as an artifact, then open it with part file and lease true.",
            field="attachment",
        )
    got = fetch_attachment(port, source, locator, meta.id)
    return attachment_text.extract(got.meta.media_type, got.data)


def fetch_attachment(
    port: MailPort, source: str, locator: str, attachment_id: str
) -> AttachmentBytes:
    """An attachment's bytes, in memory only, checked against the hash the source gave."""
    got = port.attachment(source, locator, attachment_id)
    if sha256_bytes(got.data) != got.sha256:
        raise ChamberlainError(
            ErrorCode.ARTIFACT_HASH_MISMATCH, "The attachment did not match its hash."
        )
    return got


def _contact(ctx: Context, request: OpenRequest) -> OpenResponse:
    source, locator = refs.locate(ctx.db, request.handle)
    contact = ctx.sources.contacts_port(source).read(source, locator)
    text = "\n".join([contact.name, *contact.emails])
    content, window = _page(text, request, ContentKind.CONTACT)
    return OpenResponse(
        handle=request.handle,
        view=ContactView(handle=request.handle, source=source),
        content=content,
        range=window,
    )


def _calendar_event(ctx: Context, request: OpenRequest) -> OpenResponse:
    source, locator = refs.locate(ctx.db, request.handle)
    event = ctx.sources.calendar_port(source).read(source, locator)
    view = CalendarEventView(
        handle=request.handle,
        source=source,
        start=event.fields.start,
        end=event.fields.end,
        all_day=event.fields.all_day,
        status=event.status.value,
        etag=event.etag,
        attendee_count=len(event.fields.attendees),
        repeats="series" if event.is_series else "occurrence" if event.is_occurrence else None,
        series=(
            refs.remember(
                ctx.db, ctx.clock, HandleKind.CALENDAR_EVENT, source, event.series_locator
            )
            if event.is_occurrence and event.series_locator is not None
            else None
        ),
    )
    if request.part is not OpenPart.BODY:
        return OpenResponse(handle=request.handle, view=view)
    fields = event.fields
    lines = [
        fields.title,
        f"Where: {fields.location}",
        f"Who: {', '.join(fields.attendees)}",
        fields.description,
    ]
    if event.is_series:
        rule = fields.recurrence
        words = (
            describe(rule)
            if rule is not None
            else "in a way this harness cannot describe; change or cancel it as a whole"
        )
        lines.insert(
            1, f"Repeats: {words}. This is the whole series; its times are the first date's."
        )
    elif event.is_occurrence:
        lines.insert(1, "One date of a repeating event; view.series is the whole series.")
    text = "\n".join(lines)
    content, window = _page(text, request, ContentKind.CALENDAR_EVENT)
    return OpenResponse(handle=request.handle, view=view, content=content, range=window)
