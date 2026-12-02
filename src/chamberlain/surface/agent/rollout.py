"""Read the displayable parts of Codex rollout JSONL without loading a whole session."""

import os
import re
from collections.abc import Iterator
from pathlib import Path
from typing import Literal, cast

from chamberlain.schema.errors import ChamberlainError
from chamberlain.surface.agent import jsonl
from chamberlain.surface.agent.jsonl import (
    MAX_LINE_BYTES,
    MAX_PAGE_BYTES,
    TOOL_NAME,
    ChatItem,
    decode,
    display_text,
    json_object,
    json_string,
    records,
    timestamp,
)

_MAX_TURN_BYTES = 4 * MAX_PAGE_BYTES
_QUIET_TURNS = 3
_AUTOMATION_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,127}")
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
_APP_MARKUP = re.compile(
    r"<heartbeat>.*?</heartbeat>|^[ \t]*::[a-z][a-z-]*\{[^\n]*\}[ \t]*$", re.DOTALL | re.MULTILINE
)
"""Codex Desktop's own markup in replies: heartbeat decisions and inbox or browser cards."""


def session_meta(path: Path) -> dict[str, object]:
    """Read only the session header. A rollout still being created has no header yet."""
    try:
        with path.open("rb") as stream:
            line = stream.readline(MAX_LINE_BYTES + 1)
    except FileNotFoundError:
        return {}
    if len(line) > MAX_LINE_BYTES or not line.endswith(b"\n"):
        return {}
    row = decode(line)
    return json_object(row.get("payload")) if row.get("type") == "session_meta" else {}


def latest_turn_model(path: Path) -> dict[str, str | None] | None:
    """Read the last recorded model selection without loading the whole conversation."""
    latest = None
    try:
        with path.open("rb") as stream:
            end = stream.seek(0, 2)
            offset = max(0, end - _MAX_TURN_BYTES)
            for row, _ in records(stream, offset, budget=_MAX_TURN_BYTES):
                if row.get("type") != "turn_context":
                    continue
                context = json_object(row.get("payload"))
                model = json_string(context.get("model"))
                effort = json_string(context.get("effort") or context.get("reasoning_effort"))
                if model and TOOL_NAME.fullmatch(model):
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
        part = json_object(entry)
        value = part.get("text")
        if part.get("type") != wanted or not isinstance(value, str):
            continue
        if role == "user" and value.lstrip().startswith(_INSTRUCTION_PREFIXES):
            continue
        if value.strip():
            parts.append(value)
    return "\n".join(parts)


def _owner_cards(tool: str, raw: object) -> tuple[str, ...]:
    result = decode(raw.encode()) if isinstance(raw, str) else json_object(raw)
    envelope = (
        json_object(result.get("structuredContent") or result.get("structured_content")) or result
    )
    if envelope.get("ok", True) is not True or envelope.get("tool", tool) != tool:
        return ()
    data = json_object(envelope.get("data"))
    if tool == "propose":
        handle = json_string(data.get("owner_card"))
        return (handle,) if handle and _OWNER_GRANT.fullmatch(handle) else ()
    actions = json_object(data.get("card")).get("actions")
    if tool != "card" or not isinstance(actions, list):
        return ()
    return tuple(
        handle
        for entry in cast(list[object], actions)
        if (fields := json_object(entry)).get("for_owner") is True
        and (handle := json_string(fields.get("handle")))
        and _OWNER_ACTION.fullmatch(handle)
    )


def _item(row: dict[str, object], offset: int) -> ChatItem | None:
    payload = json_object(row.get("payload"))
    kind = payload.get("type")
    when = timestamp(row)
    if row.get("type") == "response_item":
        # Native event_msg mirrors may straddle pages. Use the persisted model item
        # representation consistently instead of trying to deduplicate by text or timing.
        role = json_string(payload.get("role"))
        if kind == "message" and (role == "user" or role == "assistant"):
            text = display_text(_message(payload, role))
            if role == "assistant":
                text = re.sub(r"\n{3,}", "\n\n", _APP_MARKUP.sub("", text)).strip()
            phase = payload.get("phase")
            shown_phase = phase if phase in ("commentary", "final_answer") else None
            if text:
                return ChatItem(role, text, offset, when, json_string(shown_phase))
        if kind in ("function_call", "custom_tool_call"):
            name = json_string(payload.get("name"))
            text = f"Used {name}" if name and TOOL_NAME.fullmatch(name) else "Used a tool"
            return ChatItem("tool", text, offset, when)
        if kind == "web_search_call":
            return ChatItem("tool", "Searched the web", offset, when)
        name = json_string(payload.get("name"))
        if (
            kind == "function_call_output"
            and payload.get("namespace") == "mcp__chamberlain"
            and name in ("card", "propose")
            and (cards := _owner_cards(name, payload.get("output")))
        ):
            return ChatItem(
                "tool", "Chamberlain needs your response", offset, when, owner_cards=cards
            )
    if row.get("type") == "event_msg":
        completed = json_object(payload.get("item"))
        tool = json_string(completed.get("tool"))
        if (
            kind == "item_completed"
            and completed.get("type") == "mcp_tool_call"
            and completed.get("server") in ("chamberlain", "mcp__chamberlain")
            and tool in ("card", "propose")
            and (cards := _owner_cards(tool, completed.get("result")))
        ):
            return ChatItem(
                "tool", "Chamberlain needs your response", offset, when, owner_cards=cards
            )
        if kind in ("task_complete", "turn_complete"):
            return ChatItem("completion", "Turn completed", offset, when, status="completed")
        if kind == "turn_aborted":
            return ChatItem("completion", "Turn interrupted", offset, when, status="interrupted")
    return None


def _items(row: dict[str, object], offset: int) -> list[ChatItem]:
    """A rollout record shows as one item at most."""
    item = _item(row, offset)
    return [] if item is None else [item]


def has_opening_line(path: Path, marker: str) -> bool:
    """Match one exact line of the first actual user input within the first read budget."""
    if not marker or marker.splitlines() != [marker]:
        return False
    try:
        with path.open("rb") as stream:
            for row, _ in records(stream, 0):
                payload = json_object(row.get("payload"))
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
    roots = json_object(payload.get("thread_settings")).get("runtime_workspace_roots")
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
    attribution = json_object(payload.get("turn_attribution"))
    turn = json_string(payload.get("turn_id"))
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
        and bool(json_string(payload.get("id")))
        and json_object(payload.get("internal_chat_message_metadata_passthrough")).get("turn_id")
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
    meta = json_object(header.get("payload"))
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
        payload = json_object(row.get("payload"))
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
                output = json_string(payload.get("output"))
                if output is None or not _prompt_has_exact_line(
                    output, next(iter(automation_ids)), markers
                ):
                    return False
                # Today's Desktop writes the canonical result and then its native mirror.
                # The mirror binds the exact result to the exact thread and root turn.
                row = next(records, None)
                if row is None:
                    return False
                mirror = json_object(row.get("payload"))
                item = json_object(mirror.get("item"))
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
            rows = (row for row, _ in records(stream, 0))
            return _native_automation_match(rows, thread, home, markers)
    except FileNotFoundError:
        return False
    except OSError:
        raise _unavailable() from None


def _is_dispatch_start(payload: dict[str, object], thread: str, token: str, session: str) -> bool:
    if payload.get("thread_id") != thread:
        return False
    item = json_object(payload.get("item"))
    if (
        item.get("type") not in ("McpToolCall", "mcp_tool_call")
        or item.get("server") not in ("chamberlain", "mcp__chamberlain")
        or item.get("tool") != "start"
        or item.get("status") != "completed"
    ):
        return False
    request = json_object(item.get("arguments"))
    result = json_object(item.get("result"))
    reply = json_object(result.get("structuredContent") or result.get("structured_content"))
    return (
        request.get("purpose") == "scheduled"
        and request.get("scheduled_dispatch") == token
        and result.get("isError") is not True
        and reply.get("ok", True) is True
        and "error" not in reply
        and json_object(reply.get("data")).get("session") == session
    )


def dispatch_turn_ended(path: Path, thread: str, token: str, session: str) -> bool:
    """Prove one native turn bound the exact dispatch and later ended, within a bounded tail."""
    bound: set[str] = set()
    ended: set[str] = set()
    try:
        with path.open("rb") as stream:
            size = stream.seek(0, 2)
            offset = max(0, size - _MAX_TURN_BYTES)
            for row, _ in records(stream, offset, size - offset):
                if row.get("type") != "event_msg":
                    continue
                payload = json_object(row.get("payload"))
                turn_id = json_string(payload.get("turn_id"))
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


def read_page(path: Path, after_offset: int = 0) -> tuple[list[ChatItem], int, bool]:
    """One page of the rollout (see `jsonl.read_page`). Render the text as text nodes."""
    return jsonl.read_page(path, after_offset, _items, "Codex")


def can_continue_quiet_day(path: Path) -> bool:
    """A bounded log with at most the three pass turns and spare model context."""
    try:
        with path.open("rb") as stream:
            size = stream.seek(0, 2)
            if size > MAX_PAGE_BYTES:
                return False
            started = completed = consumed = 0
            spare_context = False
            for row, offset in records(stream, 0):
                consumed = offset
                payload = json_object(row.get("payload"))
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
                    info = json_object(payload.get("info"))
                    if info:
                        usage = json_object(info.get("last_token_usage"))
                        used, window = usage.get("input_tokens"), info.get("model_context_window")
                        spare_context = (
                            type(used) is int and type(window) is int and 0 < used < window // 2
                        )
            return consumed == size and 0 < started == completed <= _QUIET_TURNS and spare_context
    except OSError:
        return False


def _unavailable() -> ChamberlainError:
    return jsonl.unavailable("Codex")
