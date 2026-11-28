"""Notes the person leaves for the assistant (the `user.note` event).

Contract: docs/contracts/07-attention.md. General notes fit in the event summary. A card note
is read by opening its card and stays until acknowledged or withdrawn. The audit stores a hash,
not the note text (G-21).
"""

from chamberlain.app.context import Context
from chamberlain.domain.canonical import sha256_text
from chamberlain.limits import CARD_OWNER_NOTE_MAX
from chamberlain.memory.repo import get_card
from chamberlain.runs import repo
from chamberlain.runs.tuning import NOTE_MAX_CHARS, VIEWER_ACTOR
from chamberlain.schema.errors import ChamberlainError, ErrorCode
from chamberlain.store.db import transaction
from chamberlain.store.migrate import stamp


def clean_note(text: str) -> str:
    """One line of plain text within the limit, or `request.invalid`."""
    one_line = " ".join(text.split())
    if not one_line or len(one_line) > NOTE_MAX_CHARS or not one_line.isprintable():
        raise ChamberlainError(
            ErrorCode.REQUEST_INVALID,
            f"A note is one line of 1 to {NOTE_MAX_CHARS} characters.",
            field="text",
        )
    return one_line


def clean_card_note(text: str) -> str:
    note = text.replace("\r\n", "\n").replace("\r", "\n").strip()
    if not 1 <= len(note) <= CARD_OWNER_NOTE_MAX or not note.replace("\n", " ").isprintable():
        raise ChamberlainError(
            ErrorCode.REQUEST_INVALID,
            f"A card note is 1 to {CARD_OWNER_NOTE_MAX} printable characters.",
            field="text",
        )
    return note


def add_note(ctx: Context, text: str, *, card: str | None = None) -> int:
    """Store and audit a note that attention will raise as `user.note`."""
    note = clean_note(text) if card is None else clean_card_note(text)
    with transaction(ctx.db):
        if card is not None:
            target = get_card(ctx.db, card)
            if target is None or target["state"] != "open":
                raise ChamberlainError(
                    ErrorCode.REQUEST_INVALID, "Choose an open card for the note.", field="card"
                )
        number = repo.insert_note(ctx.db, note, stamp(ctx.clock), card)
        ctx.services.audit.append(
            actor=VIEWER_ACTOR,
            kind="user.note",
            subject=card,
            summary="The person left a note for the assistant.",
            payload_sha256=sha256_text(note),
        )
    return number


def withdraw_note(ctx: Context, number: int) -> None:
    """The person takes a note back; the event expires at the next tick."""
    with transaction(ctx.db):
        note = repo.withdraw_note(ctx.db, number)
        if note is None:
            raise ChamberlainError(ErrorCode.REQUEST_UNKNOWN_HANDLE, "There is no pending note.")
        ctx.services.audit.append(
            actor=VIEWER_ACTOR,
            kind="user.note",
            subject=note.card,
            summary="The person withdrew a note.",
        )


def acknowledge_card_note(ctx: Context, number: int, card: str, *, actor: str) -> None:
    if repo.acknowledge_card_note(ctx.db, number, card):
        ctx.services.audit.append(
            actor=actor,
            kind="user.note",
            subject=card,
            summary="The agent acknowledged a card note.",
        )
