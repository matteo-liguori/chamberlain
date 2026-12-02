"""Find and read Claude Code session transcripts (`<config>/projects/<folder>/<session>.jsonl`).

The folder name is derived from the working folder by Claude Code (and shortened with a hash for
a long path), so a session is found by its ID under every project folder, never by the name."""

import json
import re
from collections.abc import Iterator
from pathlib import Path
from typing import cast
from uuid import UUID

from chamberlain.review.homes import agent_homes
from chamberlain.schema.errors import ChamberlainError, ErrorCode
from chamberlain.surface.agent.rollout import ChatItem, complete_record_waiting, display_text

START_TOOL = "mcp__chamberlain__start"
_MAX_BYTES = 32 * 1024 * 1024
NEWLINE = bytes([10])
_MAX_LINE_BYTES = 256 * 1024
_MAX_PAGE_BYTES = 1024 * 1024
_MAX_PAGE_ITEMS = 200
_TOOL_NAME = re.compile(r"[A-Za-z0-9_.-]{1,120}")
_MARKUP = ("<system-reminder>", "<command-", "<local-command-")


def session_uuid(session_id: str) -> str:
    try:
        return str(UUID(session_id))
    except ValueError:
        return ""


def find(session_id: str) -> Path | None:
    """The session's transcript, or None before its first turn has written one."""
    ident = session_uuid(session_id)
    if not ident:
        return None
    try:
        return next(iter(sorted(agent_homes().claude_transcripts.glob(f"*/{ident}.jsonl"))), None)
    except OSError:
        return None


def _object(value: object) -> dict[str, object]:
    return cast(dict[str, object], value) if isinstance(value, dict) else {}


def _rows(path: Path) -> Iterator[dict[str, object]]:
    if path.stat().st_size > _MAX_BYTES:
        return
    with path.open("rb") as stream:
        for line in stream:
            try:
                yield _object(json.loads(line))
            except (ValueError, RecursionError):
                continue


def _blocks(row: dict[str, object]) -> list[dict[str, object]]:
    content = _object(row.get("message")).get("content")
    if not isinstance(content, list):
        return []
    return [_object(block) for block in cast(list[object], content)]


def dispatch_turn_ended(session_id: str, token: str, session: str) -> bool:
    """True once the pass's session has called `start` with this dispatch code and the last
    thing in the transcript is an assistant message that ended its turn. A later stage's prompt
    after it makes the answer False again, and a turn killed mid-way never ends (the ordinary
    idle end of a session settles it)."""
    path = find(session_id)
    if path is None:
        return False
    started = False
    last: dict[str, object] | None = None
    try:
        for row in _rows(path):
            if row.get("isSidechain") is True or row.get("type") not in ("user", "assistant"):
                continue
            last = row
            if row.get("type") == "assistant":
                for block in _blocks(row):
                    if (
                        block.get("type") == "tool_use"
                        and block.get("name") == START_TOOL
                        and _object(block.get("input")).get("scheduled_dispatch") == token
                    ):
                        started = True
    except OSError:
        return False
    return (
        started
        and last is not None
        and last.get("type") == "assistant"
        and _object(last.get("message")).get("stop_reason") == "end_turn"
    )


def _items(row: dict[str, object], offset: int) -> list[ChatItem]:
    """What the viewer shows of one record. Claude writes one record per content block, and a
    tool's result as a `user` record of `tool_result` blocks, which is not the owner speaking."""
    kind = row.get("type")
    if row.get("isSidechain") is True or kind not in ("user", "assistant"):
        return []
    stamp = row.get("timestamp")
    when = stamp if isinstance(stamp, str) and len(stamp) <= 40 else None
    message = _object(row.get("message"))
    content = message.get("content")
    shown: list[ChatItem] = []
    if kind == "user":
        texts = [content] if isinstance(content, str) else []
        texts += [
            block.get("text")
            for block in _blocks(row)
            if block.get("type") == "text" and isinstance(block.get("text"), str)
        ]
        for text in texts:
            if isinstance(text, str) and text.strip() and not text.lstrip().startswith(_MARKUP):
                shown.append(ChatItem("user", display_text(text), offset, when))
        return shown
    for block in _blocks(row):
        text, name = block.get("text"), block.get("name")
        if block.get("type") == "text" and isinstance(text, str) and text.strip():
            shown.append(ChatItem("assistant", display_text(text.strip()), offset, when))
        elif block.get("type") == "tool_use":
            tool = name.removeprefix("mcp__chamberlain__") if isinstance(name, str) else ""
            label = f"Used {tool}" if _TOOL_NAME.fullmatch(tool) else "Used a tool"
            shown.append(ChatItem("tool", label, offset, when))
    if message.get("stop_reason") == "end_turn":
        shown.append(ChatItem("completion", "Turn completed", offset, when, status="completed"))
    return shown


def read_page(path: Path, after_offset: int = 0) -> tuple[list[ChatItem], int, bool]:
    """Display-only items, the next byte offset and whether a complete record is already waiting
    past the page limit, like the Codex log reader: complete lines only, bounded pages. Render
    the text as text nodes."""
    if after_offset < 0:
        raise ChamberlainError(ErrorCode.REQUEST_BAD_CURSOR, "The chat offset cannot be negative.")
    items: list[ChatItem] = []
    offset = after_offset
    try:
        with path.open("rb") as stream:
            if after_offset > stream.seek(0, 2):
                raise ChamberlainError(ErrorCode.CURSOR_EXPIRED, "The chat log was replaced.")
            stream.seek(after_offset)
            while offset - after_offset < _MAX_PAGE_BYTES and len(items) < _MAX_PAGE_ITEMS:
                line = stream.readline(_MAX_LINE_BYTES + 1)
                if not line or not (line.endswith(NEWLINE) or len(line) > _MAX_LINE_BYTES):
                    break  # the end, or a record still being written
                offset += len(line)
                try:
                    row = _object(json.loads(line))
                except (ValueError, RecursionError):
                    continue
                items.extend(_items(row, offset))
            more = complete_record_waiting(stream, offset)
    except OSError:
        raise ChamberlainError(
            ErrorCode.SOURCE_UNAVAILABLE, "The Claude chat log is unavailable."
        ) from None
    return items, offset, more


def read(path: Path, after_offset: int = 0) -> tuple[list[ChatItem], int]:
    """Display-only items and the next byte offset. Render the text as text nodes."""
    items, offset, _ = read_page(path, after_offset)
    return items, offset
