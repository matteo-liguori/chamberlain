"""Find and read Claude Code session transcripts (`<config>/projects/<folder>/<session>.jsonl`).

The folder name is derived from the working folder by Claude Code (and shortened with a hash for
a long path), so a session is found by its ID under every project folder, never by the name."""

from collections.abc import Iterator
from pathlib import Path
from typing import cast
from uuid import UUID

from chamberlain.review.homes import agent_homes
from chamberlain.surface.agent import jsonl
from chamberlain.surface.agent.jsonl import (
    TOOL_NAME,
    ChatItem,
    decode,
    display_text,
    json_object,
    timestamp,
)

START_TOOL = "mcp__chamberlain__start"
_MAX_BYTES = 32 * 1024 * 1024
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


def _rows(path: Path) -> Iterator[dict[str, object]]:
    """Every record of a whole transcript, however long its lines (a line that is not JSON reads
    as an empty record)."""
    if path.stat().st_size > _MAX_BYTES:
        return
    with path.open("rb") as stream:
        for line in stream:
            yield decode(line)


def _blocks(row: dict[str, object]) -> list[dict[str, object]]:
    content = json_object(row.get("message")).get("content")
    if not isinstance(content, list):
        return []
    return [json_object(block) for block in cast(list[object], content)]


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
                        and json_object(block.get("input")).get("scheduled_dispatch") == token
                    ):
                        started = True
    except OSError:
        return False
    return (
        started
        and last is not None
        and last.get("type") == "assistant"
        and json_object(last.get("message")).get("stop_reason") == "end_turn"
    )


def _items(row: dict[str, object], offset: int) -> list[ChatItem]:
    """What the viewer shows of one record. Claude writes one record per content block, and a
    tool's result as a `user` record of `tool_result` blocks, which is not the owner speaking."""
    kind = row.get("type")
    if row.get("isSidechain") is True or kind not in ("user", "assistant"):
        return []
    when = timestamp(row)
    message = json_object(row.get("message"))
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
            label = f"Used {tool}" if TOOL_NAME.fullmatch(tool) else "Used a tool"
            shown.append(ChatItem("tool", label, offset, when))
    if message.get("stop_reason") == "end_turn":
        shown.append(ChatItem("completion", "Turn completed", offset, when, status="completed"))
    return shown


def read_page(path: Path, after_offset: int = 0) -> tuple[list[ChatItem], int, bool]:
    """One page of the transcript (see `jsonl.read_page`). Render the text as text nodes."""
    return jsonl.read_page(path, after_offset, _items, "Claude")
