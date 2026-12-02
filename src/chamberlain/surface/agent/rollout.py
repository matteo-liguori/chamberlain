"""Read the displayable parts of Codex rollout JSONL without loading a whole session."""

import json
import os
import re
import unicodedata
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO, Literal, cast

from chamberlain.schema.errors import ChamberlainError, ErrorCode

MAX_LINE_BYTES = 256 * 1024
MAX_PAGE_BYTES = 1024 * 1024
_MAX_TURN_BYTES = 4 * MAX_PAGE_BYTES
MAX_PAGE_ITEMS = 200
_MAX_TEXT = 12_000
_QUIET_TURNS = 3
_AUTOMATION_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,127}")
_TOOL_NAME = re.compile(r"[A-Za-z0-9_.-]{1,120}")
_OWNER_GRANT = re.compile(r"grant_[a-z0-9]{8,32}")
_OWNER_ACTION = re.compile(r"act_[a-z0-9]{8,32}")
_INSTRUCTION_PREFIXES = (
    "# AGENTS.md instructions",
    "<environment_context>",
    "<skill>",
    "<skill ",
    "<system-reminder>",
    "<developer_instructions>",
    "<user_action>",
)
_BIDI_CONTROLS = frozenset("\u202a\u202b\u202c\u202d\u202e\u2066\u2067\u2068\u2069")
_APP_MARKUP = re.compile(
    r"<heartbeat>.*?</heartbeat>|^[ \t]*::[a-z][a-z-]*\{[^\n]*\}[ \t]*$", re.DOTALL | re.MULTILINE
)
"""Codex Desktop's own markup in replies: heartbeat decisions and inbox or browser cards."""


@dataclass(frozen=True)
class ChatItem:
    kind: Literal["user", "assistant", "tool", "completion"]
    text: str
    offset: int
    timestamp: str | None
    phase: str | None = None
    status: str | None = None
    owner_cards: tuple[str, ...] = ()


def _object(value: object) -> dict[str, object]:
    return cast(dict[str, object], value) if isinstance(value, dict) else {}


def _string(value: object) -> str | None:
    return value if isinstance(value, str) else None


def _decode(line: bytes) -> dict[str, object]:
    try:
        return _object(json.loads(line))
    except (ValueError, RecursionError):
        return {}


def session_meta(path: Path) -> dict[str, object]:
    """Read only the session header. A rollout still being created has no header yet."""
    try:
        with path.open("rb") as stream:
            line = stream.readline(MAX_LINE_BYTES + 1)
    except FileNotFoundError:
        return {}
    if len(line) > MAX_LINE_BYTES or not line.endswith(b"\n"):
        return {}
    row = _decode(line)
    return _object(row.get("payload")) if row.get("type") == "session_meta" else {}


def _records(
    stream: BinaryIO, offset: int, budget: int = MAX_PAGE_BYTES
) -> Iterator[tuple[dict[str, object], int]]:
    """Yield complete records and consumed offsets, including skipped oversized records."""
    if offset:
        stream.seek(offset - 1)
        skipping = stream.read(1) != b"\n"
    else:
        skipping = False
    end = offset + budget
    while offset < end:
        limit = min(MAX_LINE_BYTES + 1, end - offset)
        line = stream.readline(limit)
        if not line:
            return
        complete = line.endswith(b"\n")
        oversized = len(line) > MAX_LINE_BYTES
        if not (complete or oversized or skipping):
            return  # Incomplete tail, or a record that can fit on the next page.
        offset += len(line)
        row = _decode(line) if complete and not (skipping or oversized) else {}
        yield row, offset
        skipping = not complete


def latest_turn_model(path: Path) -> dict[str, str | None] | None:
    """Read the last recorded model selection without loading the whole conversation."""
    latest = None
    try:
        with path.open("rb") as stream:
            end = stream.seek(0, 2)
            offset = max(0, end - _MAX_TURN_BYTES)
            stream.seek(0)
            for row, _ in _records(stream, offset, budget=_MAX_TURN_BYTES):
                if row.get("type") != "turn_context":
                    continue
                context = _object(row.get("payload"))
                model = _string(context.get("model"))
                effort = _string(context.get("effort") or context.get("reasoning_effort"))
                if model and _TOOL_NAME.fullmatch(model):
                    latest = {
                        "model": model,
                        "effort": effort
                        if effort
                        in (
                            "none",
                            "minimal",
                            "low",
                            "medium",
                            "high",
                            "xhigh",
                            "max",
                            "ultra",
                        )
                        else None,
                    }
    except OSError:
        return None
    return latest


def _message(payload: dict[str, object], role: Literal["user", "assistant"]) -> str:
    content = payload.get("content")
    if not isinstance(content, list):
        return ""
    wanted = "input_text" if role == "user" else "output_text"
    parts: list[str] = []
    for entry in cast(list[object], content):
        part = _object(entry)
        value = part.get("text")
        if part.get("type") != wanted or not isinstance(value, str):
            continue
        if role == "user" and value.lstrip().startswith(_INSTRUCTION_PREFIXES):
            continue
        if value.strip():
            parts.append(value)
    return "\n".join(parts)


def _display_text(text: str) -> str:
    display = "".join(
        char
        for char in text
        if char in "\n\t"
        or (char not in _BIDI_CONTROLS and unicodedata.category(char) not in {"Cc", "Cs"})
    )
    return display if len(display) <= _MAX_TEXT else display[:_MAX_TEXT] + "…"


def display_text(text: str) -> str:
    """Text safe to show as text: no control or bidirectional characters, bounded."""
    return _display_text(text)


def _owner_cards(tool: str, raw: object) -> tuple[str, ...]:
    result = _decode(raw.encode()) if isinstance(raw, str) else _object(raw)
    envelope = (
        _object(result.get("structuredContent") or result.get("structured_content")) or result
    )
    if envelope.get("ok", True) is not True or envelope.get("tool", tool) != tool:
        return ()
    data = _object(envelope.get("data"))
    if tool == "propose":
        handle = _string(data.get("owner_card"))
        return (handle,) if handle and _OWNER_GRANT.fullmatch(handle) else ()
    actions = _object(data.get("card")).get("actions")
    if tool != "card" or not isinstance(actions, list):
        return ()
    return tuple(
        handle
        for entry in cast(list[object], actions)
        if (fields := _object(entry)).get("for_owner") is True
        and (handle := _string(fields.get("handle")))
        and _OWNER_ACTION.fullmatch(handle)
    )


def _item(row: dict[str, object], offset: int) -> ChatItem | None:
    payload = _object(row.get("payload"))
    kind = payload.get("type")
    date = _string(row.get("timestamp"))
    timestamp = date if date and len(date) <= 40 else None
    if row.get("type") == "response_item":
        # Native event_msg mirrors may straddle pages. Use the persisted model item
        # representation consistently instead of trying to deduplicate by text or timing.
        role = _string(payload.get("role"))
        if kind == "message" and (role == "user" or role == "assistant"):
            text = _display_text(_message(payload, role))
            if role == "assistant":
                text = re.sub(r"\n{3,}", "\n\n", _APP_MARKUP.sub("", text)).strip()
            phase = payload.get("phase")
            shown_phase = phase if phase in ("commentary", "final_answer") else None
            if text:
                return ChatItem(role, text, offset, timestamp, _string(shown_phase))
        if kind in ("function_call", "custom_tool_call"):
            name = _string(payload.get("name"))
            text = f"Used {name}" if name and _TOOL_NAME.fullmatch(name) else "Used a tool"
            return ChatItem("tool", text, offset, timestamp)
        if kind == "web_search_call":
            return ChatItem("tool", "Searched the web", offset, timestamp)
        name = _string(payload.get("name"))
        if (
            kind == "function_call_output"
            and payload.get("namespace") == "mcp__chamberlain"
            and name in ("card", "propose")
            and (cards := _owner_cards(name, payload.get("output")))
        ):
            return ChatItem(
                "tool", "Chamberlain needs your response", offset, timestamp, owner_cards=cards
            )
    if row.get("type") == "event_msg":
        completed = _object(payload.get("item"))
        tool = _string(completed.get("tool"))
        if (
            kind == "item_completed"
            and completed.get("type") == "mcp_tool_call"
            and completed.get("server") in ("chamberlain", "mcp__chamberlain")
            and tool in ("card", "propose")
            and (cards := _owner_cards(tool, completed.get("result")))
        ):
            return ChatItem(
                "tool", "Chamberlain needs your response", offset, timestamp, owner_cards=cards
            )
        if kind in ("task_complete", "turn_complete"):
            return ChatItem("completion", "Turn completed", offset, timestamp, status="completed")
        if kind == "turn_aborted":
            return ChatItem(
                "completion", "Turn interrupted", offset, timestamp, status="interrupted"
            )
    return None


def has_opening_line(path: Path, marker: str) -> bool:
    """Match one exact line of the first actual user input within the first read budget."""
    if not marker or marker.splitlines() != [marker]:
        return False
    try:
        with path.open("rb") as stream:
            for row, _ in _records(stream, 0):
                payload = _object(row.get("payload"))
                if (
                    row.get("type") == "response_item"
                    and payload.get("type") == "message"
                    and payload.get("role") == "user"
                    and (opening := _message(payload, "user"))
                ):
                    return marker in opening.splitlines()
    except FileNotFoundError:
        return False
    except OSError:
        raise _unavailable() from None
    return False


def native_path(raw: str) -> Path:
    """Normalise extended-length Windows paths as recorded by Desktop."""
    if os.name != "nt":
        return Path(raw)
    if raw.startswith("\\\\?\\UNC\\"):
        return Path("\\\\" + raw[8:])
    return Path(raw.removeprefix("\\\\?\\"))


def _automation_setting_ids(payload: dict[str, object], automations: Path) -> set[str]:
    roots = _object(payload.get("thread_settings")).get("runtime_workspace_roots")
    if not isinstance(roots, list):
        return set()
    matches: set[str] = set()
    for raw in cast(list[object], roots):
        if isinstance(raw, str):
            candidate = native_path(raw)
            if candidate.parent == automations and _AUTOMATION_ID.fullmatch(candidate.name):
                matches.add(candidate.name)
    return matches


def _scheduled_cron_turn(payload: dict[str, object]) -> str | None:
    attribution = _object(payload.get("turn_attribution"))
    turn = _string(payload.get("turn_id"))
    if (
        not turn
        or payload.get("root_turn_id") != turn
        or attribution.get("turn_id") != turn
        or attribution.get("root_turn_id") != turn
        or attribution.get("parent_turn_id") is not None
        or attribution.get("initiating_agent_path") is not None
        or attribution.get("turn_trigger") != "automation_cron_scheduled"
    ):
        return None
    return turn


def _prompt_result(payload: dict[str, object], turn: str) -> bool:
    return (
        payload.get("type") == "function_call_output"
        and payload.get("name") == "automation_update"
        and payload.get("namespace") == "codex_app"
        and "call_id" not in payload
        and bool(_string(payload.get("id")))
        and _object(payload.get("internal_chat_message_metadata_passthrough")).get("turn_id")
        == turn
    )


def _prompt_has_exact_line(result: str, automation_id: str, markers: tuple[str, ...]) -> bool:
    lines = result.splitlines()
    return (
        len(lines) > 5
        and lines[0].startswith("Automation: ")
        and lines[1] == f"Automation ID: {automation_id}"
        and lines[2] == f"Automation memory: $CODEX_HOME/automations/{automation_id}/memory.md"
        and lines[3].startswith("Last run:")
        and lines[4] == ""
        and any(marker in lines[5:] for marker in markers)
    )


def _native_automation_match(
    records: Iterator[dict[str, object]],
    thread: str,
    home: Path,
    markers: tuple[str, ...],
) -> bool:
    header = next(records, None)
    if header is None:
        return False
    meta = _object(header.get("payload"))
    if (
        header.get("type") != "session_meta"
        or meta.get("id") != thread
        or meta.get("source") != "vscode"
        or meta.get("originator") != "Codex Desktop"
        or meta.get("thread_source") != "automation"
    ):
        return False
    automations = native_path(str(home.absolute())) / "automations"
    automation_ids: set[str] = set()
    turn: str | None = None
    for row in records:
        payload = _object(row.get("payload"))
        kind = payload.get("type")
        match row.get("type"):
            case "event_msg":
                if kind == "thread_settings_applied":
                    if payload.get("thread_id") != thread:
                        return False
                    automation_ids.update(_automation_setting_ids(payload, automations))
                elif kind == "task_started" and turn is None:
                    turn = _scheduled_cron_turn(payload)
                    if turn is None:
                        return False
                else:
                    return False  # An emitted item or second turn is already too late.
            case "response_item":
                if kind == "additional_tools" and payload.get("role") == "developer":
                    continue
                if kind == "message" and (
                    payload.get("role") == "developer"
                    or (payload.get("role") == "user" and not _message(payload, "user"))
                ):
                    continue
                if turn is None or len(automation_ids) != 1 or not _prompt_result(payload, turn):
                    return False
                output = _string(payload.get("output"))
                if output is None or not _prompt_has_exact_line(
                    output, next(iter(automation_ids)), markers
                ):
                    return False
                # Today's Desktop writes the canonical result and then its native mirror.
                # The mirror binds the exact result to the exact thread and root turn.
                row = next(records, None)
                if row is None:
                    return False
                mirror = _object(row.get("payload"))
                item = _object(mirror.get("item"))
                return (
                    row.get("type") == "event_msg"
                    and mirror.get("type") == "item_completed"
                    and mirror.get("thread_id") == thread
                    and mirror.get("turn_id") == turn
                    and item.get("type") == "FunctionCallOutput"
                    and all(
                        item.get(key) == payload.get(key)
                        for key in ("id", "name", "namespace", "output")
                    )
                )
            case "world_state" | "turn_context":
                continue
            case _:
                return False
    return False


def has_automation_opening_line(
    path: Path, thread: str, home: Path, markers: tuple[str, ...]
) -> bool:
    """Match a native scheduled prompt without exposing developer text or tool results."""
    try:
        with path.open("rb") as stream:
            records = (row for row, _ in _records(stream, 0))
            return _native_automation_match(records, thread, home, markers)
    except FileNotFoundError:
        return False
    except OSError:
        raise _unavailable() from None


def _is_dispatch_start(payload: dict[str, object], thread: str, token: str, session: str) -> bool:
    if payload.get("thread_id") != thread:
        return False
    item = _object(payload.get("item"))
    if (
        item.get("type") not in ("McpToolCall", "mcp_tool_call")
        or item.get("server") not in ("chamberlain", "mcp__chamberlain")
        or item.get("tool") != "start"
        or item.get("status") != "completed"
    ):
        return False
    request = _object(item.get("arguments"))
    result = _object(item.get("result"))
    reply = _object(result.get("structuredContent") or result.get("structured_content"))
    return (
        request.get("purpose") == "scheduled"
        and request.get("scheduled_dispatch") == token
        and result.get("isError") is not True
        and reply.get("ok", True) is True
        and "error" not in reply
        and _object(reply.get("data")).get("session") == session
    )


def dispatch_turn_ended(path: Path, thread: str, token: str, session: str) -> bool:
    """Prove one native turn bound the exact dispatch and later ended, within a bounded tail."""
    bound: set[str] = set()
    ended: set[str] = set()
    try:
        with path.open("rb") as stream:
            size = stream.seek(0, 2)
            offset = max(0, size - _MAX_TURN_BYTES)
            stream.seek(offset)
            for row, _ in _records(stream, offset, size - offset):
                if row.get("type") != "event_msg":
                    continue
                payload = _object(row.get("payload"))
                turn_id = _string(payload.get("turn_id"))
                if not turn_id:
                    continue
                kind = payload.get("type")
                if kind == "item_completed" and _is_dispatch_start(payload, thread, token, session):
                    bound.add(turn_id)
                if kind in ("task_complete", "turn_complete", "turn_aborted") and turn_id in bound:
                    ended.add(turn_id)
    except OSError:
        return False
    return len(bound) == 1 and bound == ended


def more_waiting(stream: BinaryIO, after_offset: int, offset: int, items: int) -> bool:
    """Whether a page that read `after_offset` to `offset` stopped at its item or byte limit with
    a whole record (or an oversized one that will be skipped) starting at `offset`. A page that
    ran out of log needs no look, and a half-written last line does not count, so a caller that
    polls again at once cannot spin."""
    if items < MAX_PAGE_ITEMS and offset - after_offset < MAX_PAGE_BYTES - MAX_LINE_BYTES:
        return False
    stream.seek(offset)
    line = stream.readline(MAX_LINE_BYTES + 1)
    return line.endswith(b"\n") or len(line) > MAX_LINE_BYTES


def read_page(path: Path, after_offset: int = 0) -> tuple[list[ChatItem], int, bool]:
    """One page: display-only text, the next byte offset, and whether the page stopped at its
    item or byte limit with a complete record already waiting. Render the text as text nodes."""
    if after_offset < 0:
        raise ChamberlainError(ErrorCode.REQUEST_BAD_CURSOR, "The chat offset cannot be negative.")
    items: list[ChatItem] = []
    offset = after_offset
    try:
        with path.open("rb") as stream:
            if after_offset > stream.seek(0, 2):
                raise ChamberlainError(ErrorCode.CURSOR_EXPIRED, "The chat log was replaced.")
            stream.seek(0)
            for row, next_offset in _records(stream, after_offset):
                offset = next_offset
                if (item := _item(row, offset)) is not None:
                    items.append(item)
                    if len(items) == MAX_PAGE_ITEMS:
                        break
            more = more_waiting(stream, after_offset, offset, len(items))
    except OSError:
        raise _unavailable() from None
    return items, offset, more


def can_continue_quiet_day(path: Path) -> bool:
    """A bounded log with at most the three pass turns and spare model context."""
    try:
        with path.open("rb") as stream:
            size = stream.seek(0, 2)
            if size > MAX_PAGE_BYTES:
                return False
            stream.seek(0)
            started = completed = consumed = 0
            spare_context = False
            for row, offset in _records(stream, 0):
                consumed = offset
                payload = _object(row.get("payload"))
                kind = payload.get("type")
                if row.get("type") == "compacted" or kind == "context_compacted":
                    return False
                if row.get("type") != "event_msg":
                    continue
                if kind == "task_started":
                    started += 1
                elif kind in ("task_complete", "turn_aborted"):
                    completed += 1
                elif kind == "token_count":
                    info = _object(payload.get("info"))
                    if info:
                        usage = _object(info.get("last_token_usage"))
                        used, window = usage.get("input_tokens"), info.get("model_context_window")
                        spare_context = (
                            type(used) is int and type(window) is int and 0 < used < window // 2
                        )
            return consumed == size and 0 < started == completed <= _QUIET_TURNS and spare_context
    except OSError:
        return False


def _unavailable() -> ChamberlainError:
    return ChamberlainError(ErrorCode.SOURCE_UNAVAILABLE, "The Codex chat log is unavailable.")
