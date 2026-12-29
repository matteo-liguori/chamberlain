"""The viewer reads one email in full, and opens its attachments. Read only.

`GET /api/message/<msg_...>` is the message as plain text: who, when, the body. `GET
/api/message/<msg_...>/attachment?id=...` is one attachment in memory: its bytes as base64, and
what the page may do with them, told from the bytes (never from the sender's file name or media
type). Nothing is written to disk and nothing to mail; a read never marks the message read. The
page puts all of this in the DOM as text, so no mail markup is ever rendered.
"""

import base64
import re
from typing import Any

from chamberlain.domain.artifacts import OCTET_STREAM
from chamberlain.domain.mail import Address, AttachmentMeta, Message
from chamberlain.domain.timefmt import ts
from chamberlain.limits import VIEWER_ATTACHMENT_MAX_BYTES, VIEWER_MESSAGE_MAX_CHARS
from chamberlain.memory import attachment_text, reading
from chamberlain.ports.mail import MailPort
from chamberlain.schema.errors import ChamberlainError, ErrorCode
from chamberlain.surface.viewer.routes import Request

_UNSAFE_NAME = re.compile(r'[\x00-\x1f\x7f-\x9f\u202a-\u202e\u2066-\u2069\\/:*?"<>|]+')
_NAME_MAX = 100
_MOVED = "That message has moved or is gone from the mailbox. Ask the agent to find it again."


def message(request: Request) -> dict[str, Any]:
    """The message the handle names, as text: sender, recipients, subject, date, body, files."""
    found = _read(request)[3]
    body = attachment_text.clean(found.body_text)
    return {
        "from": _person(found.sender),
        "to": [_person(a) for a in found.to],
        "cc": [_person(a) for a in found.cc],
        "subject": found.subject,
        "date": ts(found.date),
        "body": body[:VIEWER_MESSAGE_MAX_CHARS],
        "cut_short": len(body) > VIEWER_MESSAGE_MAX_CHARS,
        "attachments": [
            {"id": a.id, "name": clean_filename(a.filename), "size": a.size}
            for a in found.attachments
        ],
    }


def attachment(request: Request) -> dict[str, Any]:
    """One attachment: `view` is how the page may show it ("image", "pdf", "text" or "file"),
    `type` the only media type a blob of it may take, `text` what it says when it is text."""
    port, source, locator, found = _read(request)
    meta = _meta(found.attachments, request.arg("id"))
    if meta.size > VIEWER_ATTACHMENT_MAX_BYTES:
        raise ChamberlainError(
            ErrorCode.REQUEST_TOO_LARGE,
            "That file is too large to open here. Open the email in your mail app.",
        )
    data = reading.fetch_attachment(port, source, locator, meta.id).data
    reply: dict[str, Any] = {
        "name": clean_filename(meta.filename),
        "size": len(data),
        "view": "file",
        "type": OCTET_STREAM,
        "text": None,
        "data": base64.b64encode(data).decode("ascii"),
    }
    if picture := attachment_text.picture_type(data):
        reply.update(view="image", type=picture)
    elif attachment_text.kind("", data) == "pdf":
        reply.update(view="pdf", type="application/pdf")
    else:
        try:
            extracted = attachment_text.extract(meta.media_type, data)
        except ChamberlainError:
            return reply
        reply.update(view="text", text=extracted.text, cut_short=extracted.info.cut_short)
    return reply


def clean_filename(name: str) -> str:
    """A name safe to show and to download as: no path, no control or reserved characters, and
    none that reverse the text and so disguise its ending."""
    cleaned = _UNSAFE_NAME.sub("_", name.rsplit("/", 1)[-1].rsplit("\\", 1)[-1]).strip(" .")
    return cleaned[:_NAME_MAX] or "attachment"


def _person(who: Address) -> str:
    return f"{who.name} <{who.address}>" if who.name else str(who.address)


def _meta(metas: tuple[AttachmentMeta, ...], wanted: str | None) -> AttachmentMeta:
    found = next((m for m in metas if m.id == wanted), None)
    if found is None:
        raise ChamberlainError(
            ErrorCode.REQUEST_UNKNOWN_HANDLE, "That message has no such attachment."
        )
    return found


def _read(request: Request) -> tuple[MailPort, str, str, Message]:
    """The port, source, locator and message; one that is gone gets a plain sentence."""
    try:
        return reading.fetch_message(request.ctx, request.match["handle"])
    except ChamberlainError as error:
        if error.code is ErrorCode.REQUEST_UNKNOWN_HANDLE:
            raise ChamberlainError(ErrorCode.REQUEST_UNKNOWN_HANDLE, _MOVED) from None
        raise
