"""The agent's own transcript, merged with the `tool_calls` rows: what the agent did, in order.

The transcript is the primary record: it holds every call, the reply as the agent got it, what
else the agent ran and what it said. The `tool_calls` rows only add the harness's timing and let
the counts reach back past the transcripts. Only facts about a reply are kept here (codes,
fields, guidance ids, sizes, the stage), plus the raw JSON for the owner's own `--full` view.
Claude Code's `projects/*/*.jsonl` and Codex's `sessions/**/*.jsonl` are both read.
"""

import json
import re
import sqlite3
from collections.abc import Iterator
from contextlib import closing
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import cast

from chamberlain.review import normalise
from chamberlain.review.homes import AgentHomes
from chamberlain.review.scan import transcript_files
from chamberlain.review.transcripts import (
    CLAUDE,
    CODEX,
    as_text,
    commands,
    is_chamberlain_tool,
    stamp,
)
from chamberlain.schema.errors import ERROR_TABLE, ErrorCode
from chamberlain.store.db import DB_NAME
from chamberlain.surface.agent.jsonl import decode, json_object, json_string
from chamberlain.writes import tool_calls

_PREFIX = re.compile(r"^(mcp[_.:\-]+)?chamberlain[_.:\-]*", re.IGNORECASE)
_HOUSEKEEPING = frozenset({"ToolSearch", "TodoWrite", "Skill", "wait", "followup_task"})
_UNPARSED = "(unparsed)"
MATCH_SLACK = 3
"""Seconds between a transcript's time and the harness's row time for the same call."""


@dataclass
class Reply:
    """What came back for a Chamberlain call, as facts. `raw` is the parsed JSON, or the text."""

    chars: int
    ok: bool
    code: str | None = None
    field: str | None = None
    retryable: bool = False
    generic: bool = False
    """An invalid-request or fault error whose fix is the table's stock sentence with no example."""
    message_chars: int = 0
    guidance: tuple[tuple[str, int, int], ...] = ()
    """(id, version, text characters) of every rule shown."""
    stage: str | None = None
    stage_complete: bool | None = None
    work: int | None = None
    session: str | None = None
    raw: object = None


@dataclass
class Call:
    n: int
    agent: str
    at: str | None
    tool: str
    args: dict[str, object]
    reply: Reply | None = None
    done: str | None = None
    ms: int | None = None
    session: str | None = None
    """Named in the arguments, or opened by this call (`start`)."""


@dataclass
class Outside:
    """Something the agent ran that was not a Chamberlain tool."""

    at: str | None
    tool: str
    patterns: tuple[str, ...] = ()


@dataclass
class Said:
    at: str | None
    text: str


@dataclass
class Transcript:
    agent: str
    path: Path
    events: list[Call | Outside | Said] = field(default_factory=lambda: [])

    @property
    def calls(self) -> list[Call]:
        return [e for e in self.events if isinstance(e, Call)]


def parse_reply(text: str, *, failed: bool) -> Reply:
    """The facts of one reply text. Text that is not an envelope is an `(unparsed)` error when
    the agent's own tool layer called it one (a validation failure before the harness ran)."""
    try:
        body = json.loads(text)
    except ValueError:
        body = None
    envelope = json_object(body)
    if "ok" not in envelope and "data" not in envelope and "error" not in envelope:
        return Reply(len(text), not failed, _UNPARSED if failed else None, raw=text)
    error = json_object(envelope.get("error"))
    data = json_object(envelope.get("data"))
    guidance = tuple(
        (str(g.get("id")), int(g.get("version") or 0), len(str(g.get("text") or "")))  # pyright: ignore[reportArgumentType]
        for g in (json_object(item) for item in items(envelope.get("guidance")))
    )
    code = json_string(error.get("code"))
    generic = (
        code in (ErrorCode.REQUEST_INVALID, ErrorCode.INTERNAL_UNEXPECTED)
        and error.get("fix") == ERROR_TABLE[ErrorCode(code)].fix
        and not error.get("example")
    )
    return Reply(
        chars=len(text),
        ok=not error and envelope.get("ok") is not False,
        code=code,
        field=json_string(error.get("field")),
        retryable=error.get("retryable") is True,
        generic=generic,
        message_chars=len(str(error.get("message") or "")),
        guidance=guidance,
        stage=json_string(data.get("stage")),
        stage_complete=done if isinstance(done := data.get("stage_complete"), bool) else None,
        work=len(items(data.get("work"))) if "work" in data else None,
        session=json_string(data.get("session")),
        raw=envelope,
    )


def items(value: object) -> list[object]:
    return list(cast(list[object], value)) if isinstance(value, list) else []


def _text_of(content: object) -> str:
    """A tool result's text: a string, or the text blocks of a list."""
    if isinstance(content, str):
        return content
    parts = (json_object(b).get("text") for b in items(content))
    return "\n".join(p for p in parts if isinstance(p, str))


def _arguments(value: object) -> dict[str, object]:
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError:
            return {}
    return json_object(value)


def _call(n: int, agent: str, at: str | None, name: str, args: dict[str, object]) -> Call:
    session = args.get("session")
    return Call(n, agent, at, _PREFIX.sub("", name) or name, args, session=json_string(session))


def _finish(call: Call, text: str, failed: bool, at: str | None, ms: int | None = None) -> None:
    call.reply = parse_reply(text, failed=failed)
    call.done, call.ms = at, ms
    call.session = call.session or call.reply.session


def _outside(agent: str, name: str, payload: dict[str, object], at: str | None) -> Outside | None:
    if name in _HOUSEKEEPING:
        return None
    found = [
        p for line in commands(agent, name, payload) for p in normalise.summarise(line).patterns
    ]
    return Outside(at, name, tuple(found))


def _claude(lines: Iterator[dict[str, object]], out: Transcript) -> None:
    by_id: dict[str, Call] = {}
    for row in lines:
        at = stamp(row.get("timestamp"))
        content = json_object(row.get("message")).get("content")
        for block in (json_object(b) for b in items(content)):
            kind = block.get("type")
            if kind == "text" and row.get("type") == "assistant":
                out.events.append(Said(at, str(block.get("text"))))
            elif kind == "tool_use":
                ident, name = str(block.get("id")), str(block.get("name"))
                if ident in by_id:
                    continue
                if is_chamberlain_tool(name):
                    call = _call(len(by_id) + 1, CLAUDE, at, name, _arguments(block.get("input")))
                    by_id[ident] = call
                    out.events.append(call)
                elif (other := _outside(CLAUDE, name, block, at)) is not None:
                    out.events.append(other)
            elif kind == "tool_result" and (call := by_id.get(str(block.get("tool_use_id")))):
                _finish(call, _text_of(block.get("content")), block.get("is_error") is True, at)


def _duration(value: object) -> int | None:
    parts = json_object(value)
    secs, nanos = parts.get("secs"), parts.get("nanos")
    if isinstance(secs, int) and isinstance(nanos, int):
        return round(secs * 1000 + nanos / 1_000_000)
    return None


def _codex(lines: Iterator[dict[str, object]], out: Transcript) -> None:
    """Each tool call is read from its `item_completed` record only: the `response_item` records
    describe the same call a second time."""
    for row in lines:
        item = json_object(json_object(row.get("payload")).get("item"))
        if row.get("type") != "event_msg" or not item:
            continue
        at, kind = stamp(row.get("timestamp")), item.get("type")
        if kind in ("McpToolCall", "mcp_tool_call"):
            server, tool = str(item.get("server")), str(item.get("tool"))
            if is_chamberlain_tool(server):
                call = _call(len(out.calls) + 1, CODEX, at, tool, _arguments(item.get("arguments")))
                result = json_object(item.get("result"))
                structured = result.get("structuredContent") or result.get("structured_content")
                text = json.dumps(structured) if structured else _text_of(result.get("content"))
                failed = result.get("isError") is True or item.get("status") == "failed"
                _finish(call, text, failed, at, _duration(item.get("duration")))
                out.events.append(call)
            else:
                out.events.append(Outside(at, f"{server}.{tool}"))
        elif kind == "CommandExecution":
            line = as_text(item.get("command")) or ""
            out.events.append(Outside(at, "shell", tuple(normalise.summarise(line).patterns)))
        elif kind == "AgentMessage":
            out.events.append(Said(at, _text_of(item.get("content"))))


def read_transcript(agent: str, path: Path) -> Transcript:
    out = Transcript(agent, path)
    with path.open("rb") as stream:
        rows = (decode(line) for line in stream)
        (_claude if agent == CLAUDE else _codex)(rows, out)
    return out


def find_transcripts(homes: AgentHomes, since: datetime | None = None) -> list[tuple[str, Path]]:
    """Transcripts (newest first) that called a Chamberlain tool, touched since `since`."""
    marker = {
        CLAUDE: re.compile(rb"mcp__chamberlain__"),
        CODEX: re.compile(rb'"server":\s*"chamberlain"'),
    }
    found: list[tuple[str, Path]] = []
    for agent, path in transcript_files(homes):
        try:
            if since and path.stat().st_mtime < since.timestamp():
                continue
            if marker[agent].search(path.read_bytes()):
                found.append((agent, path))
        except OSError:
            continue
    return found


def load_rows(data_root: Path, since: str) -> list[sqlite3.Row]:
    """The harness's `tool_calls` rows since a stamp. Read-only, and a database without the table
    (older than this code) simply has none."""
    path = data_root / DB_NAME
    if not path.is_file():
        return []
    with closing(sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True)) as db:
        db.row_factory = sqlite3.Row
        try:
            return tool_calls.calls_since(db, since)
        except sqlite3.OperationalError:
            return []


def attach(calls: list[Call], rows: list[sqlite3.Row]) -> list[sqlite3.Row]:
    """Give each call the first unused row of the same tool whose time fits it (adds the harness's
    duration). Returns the rows no transcript call explains."""
    left = list(rows)
    for call in calls:
        if call.at is None:
            continue
        low, high = _secs(call.at) - MATCH_SLACK, _secs(call.done or call.at) + MATCH_SLACK
        for row in left:
            if row["tool"] == call.tool and low <= _secs(row["at"]) <= high:
                call.ms = call.ms if call.ms is not None else row["ms"]
                left.remove(row)
                break
    return left


def _secs(value: str) -> float:
    return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()
