"""Find and read Claude Code session transcripts (`<config>/projects/<folder>/<session>.jsonl`).

The folder name is derived from the working folder by Claude Code (and shortened with a hash for
a long path), so a session is found by its ID under every project folder, never by the name."""

import json
from collections.abc import Iterator
from pathlib import Path
from typing import cast
from uuid import UUID

from chamberlain.review.homes import agent_homes

START_TOOL = "mcp__chamberlain__start"
_MAX_BYTES = 32 * 1024 * 1024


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
