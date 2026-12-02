"""Bounded pages of an agent's JSONL chat log: a Claude transcript or a Codex rollout.

Both agents append one JSON record per line while the viewer reads, so a page holds complete
lines only and its next offset is where the following page starts. Each agent's module decides
what one record shows (`read_page`'s `items_of`); the paging and the cursor live here."""

import json
import re
import unicodedata
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO, Literal, cast

from chamberlain.schema.errors import ChamberlainError, ErrorCode

MAX_LINE_BYTES = 256 * 1024
MAX_PAGE_BYTES = 1024 * 1024
MAX_PAGE_ITEMS = 200
_MAX_TEXT = 12_000
TOOL_NAME = re.compile(r"[A-Za-z0-9_.-]{1,120}")
_BIDI_CONTROLS = frozenset("‪‫‬‭‮⁦⁧⁨⁩")
_NEWLINE = b"\n"


@dataclass(frozen=True)
class ChatItem:
    kind: Literal["user", "assistant", "tool", "completion"]
    text: str
    offset: int
    timestamp: str | None
    phase: str | None = None
    status: str | None = None
    owner_cards: tuple[str, ...] = ()


def json_object(value: object) -> dict[str, object]:
    """`value` as a JSON object, or an empty one when it is anything else."""
    return cast(dict[str, object], value) if isinstance(value, dict) else {}


def json_string(value: object) -> str | None:
    return value if isinstance(value, str) else None


def decode(line: bytes) -> dict[str, object]:
    """One record, or an empty one when the line is not a JSON object."""
    try:
        return json_object(json.loads(line))
    except (ValueError, RecursionError):
        return {}


def timestamp(row: dict[str, object]) -> str | None:
    """The record's own time, when it is a short string."""
    stamp = json_string(row.get("timestamp"))
    return stamp if stamp and len(stamp) <= 40 else None


def display_text(text: str) -> str:
    """Text safe to show as text: no control or bidirectional characters, bounded."""
    display = "".join(
        char
        for char in text
        if char in "\n\t"
        or (char not in _BIDI_CONTROLS and unicodedata.category(char) not in {"Cc", "Cs"})
    )
    return display if len(display) <= _MAX_TEXT else display[:_MAX_TEXT] + "…"


def unavailable(agent: str) -> ChamberlainError:
    return ChamberlainError(ErrorCode.SOURCE_UNAVAILABLE, f"The {agent} chat log is unavailable.")


def records(
    stream: BinaryIO, offset: int, budget: int = MAX_PAGE_BYTES
) -> Iterator[tuple[dict[str, object], int]]:
    """Yield complete records and consumed offsets, including skipped oversized records (as an
    empty record). An offset inside a record skips to the next one; a record still being written
    is left for the next read."""
    if offset:
        stream.seek(offset - 1)
        skipping = stream.read(1) != _NEWLINE
    else:
        stream.seek(0)
        skipping = False
    end = offset + budget
    while offset < end:
        limit = min(MAX_LINE_BYTES + 1, end - offset)
        line = stream.readline(limit)
        if not line:
            return
        complete = line.endswith(_NEWLINE)
        oversized = len(line) > MAX_LINE_BYTES
        if not (complete or oversized or skipping):
            return  # Incomplete tail, or a record that can fit on the next page.
        offset += len(line)
        row = decode(line) if complete and not (skipping or oversized) else {}
        yield row, offset
        skipping = not complete


def _more_waiting(stream: BinaryIO, after_offset: int, offset: int, items: int) -> bool:
    """Whether a page that read `after_offset` to `offset` stopped at its item or byte limit with
    a whole record (or an oversized one that will be skipped) starting at `offset`. A page that
    ran out of log needs no look, and a half-written last line does not count, so a caller that
    polls again at once cannot spin."""
    if items < MAX_PAGE_ITEMS and offset - after_offset < MAX_PAGE_BYTES - MAX_LINE_BYTES:
        return False
    stream.seek(offset)
    line = stream.readline(MAX_LINE_BYTES + 1)
    return line.endswith(_NEWLINE) or len(line) > MAX_LINE_BYTES


def read_page(
    path: Path,
    after_offset: int,
    items_of: Callable[[dict[str, object], int], list[ChatItem]],
    agent: str,
) -> tuple[list[ChatItem], int, bool]:
    """One page: display-only items, the next byte offset, and whether the page stopped at its
    item or byte limit with a complete record already waiting. `items_of` turns one record
    (an empty one for a line that is not JSON) and the offset just past it into what the viewer
    shows of it. A record's items are never split across pages. Render the text as text nodes."""
    if after_offset < 0:
        raise ChamberlainError(ErrorCode.REQUEST_BAD_CURSOR, "The chat offset cannot be negative.")
    items: list[ChatItem] = []
    offset = after_offset
    try:
        with path.open("rb") as stream:
            if after_offset > stream.seek(0, 2):
                raise ChamberlainError(ErrorCode.CURSOR_EXPIRED, "The chat log was replaced.")
            for row, next_offset in records(stream, after_offset):
                offset = next_offset
                items.extend(items_of(row, offset))
                if len(items) >= MAX_PAGE_ITEMS:
                    break
            more = _more_waiting(stream, after_offset, offset, len(items))
    except OSError:
        raise unavailable(agent) from None
    return items, offset, more
