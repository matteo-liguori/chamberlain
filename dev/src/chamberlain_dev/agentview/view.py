"""The agent's-eye view: one Markdown page of a transcript, as the agent lived it.

Every Chamberlain call and reply in order, with the guidance shown (first time or again), errors
and retries, sizes, what the agent ran outside the tools, and what it told the owner about them.

Redacted by default, because a transcript holds the owner's mail. `shape` and `redact_reply`
are the one allow-list: keys, types, lengths, codes, fields, guidance ids, sizes and times, and
the opaque handles the harness makes. Remote text (`Content`), free text, error messages and
command arguments never pass. `full=True` is for the owner's own use.
"""

import json
import re
from typing import cast

from chamberlain.surface.agent.jsonl import json_object
from chamberlain_dev.agentview.reader import Call, Outside, Reply, Said, Transcript, items

HANDLE = re.compile(r"^[a-z]{2,6}_[a-z0-9]{8,32}$")
_KEY = re.compile(r"^[a-z_][a-z0-9_]{0,40}$")
_WORD = re.compile(r"^[a-z_.]{1,32}$")
_ENUM_KEYS = frozenset(
    {"stage", "kind", "state", "disposition", "purpose", "status", "category", "action", "type"}
)
"""Fields whose value is a harness word, not text; shown when it looks like one."""
COMPLAINTS = (
    "could not confirm",
    "couldn't confirm",
    "could not verify",
    "couldn't verify",
    "was unable to",
    "i'm unable to",
    "i am unable to",
    "unable to",
    "not able to",
    "no way to",
    "does not support",
    "doesn't support",
    "work around",
    "workaround",
)
"""The phrases that mark the agent telling the owner a tool let it down."""
FULL_LIMIT = 1500
SHAPE_LIMIT = 400


def shape(value: object, key: str = "", depth: int = 0) -> str:
    """A value as its shape: types and lengths, no text. Handles and harness words stay."""
    if isinstance(value, dict):
        fields = json_object(cast(object, value))
        if {"origin", "kind", "text"} <= fields.keys():
            return f"Content({fields.get('kind')}, {len(str(fields.get('text')))} chars)"
        if depth >= 3:
            return f"{{{len(fields)} keys}}"
        inner = ", ".join(
            f"{k if _KEY.match(k) else '?'}: {shape(v, k, depth + 1)}" for k, v in fields.items()
        )
        return "{" + inner + "}"
    if isinstance(value, list):
        listed = items(cast(object, value))
        first = f" of {shape(listed[0], key, depth + 1)}" if listed and depth < 3 else ""
        return f"[{len(listed)}{first}]"
    if isinstance(value, str):
        if HANDLE.match(value) or (key in _ENUM_KEYS and _WORD.match(value)):
            return value
        return f"str[{len(value)}]"
    return json.dumps(value)


def redact_reply(reply: Reply) -> str:
    """A reply as the facts the harness itself produced; never the error message or any text."""
    if reply.code:
        flags = [f"retryable={'yes' if reply.retryable else 'no'}"]
        flags.append("generic fix" if reply.generic else "specific fix")
        if reply.message_chars:
            flags.append(f"message {reply.message_chars} chars (not shown)")
        where = f" @{reply.field}" if reply.field else ""
        return f"ERROR {reply.code}{where} ({', '.join(flags)})"
    data = json_object(json_object(reply.raw).get("data"))
    return "ok " + (shape(data) if data else "no data")


def _tokens(chars: int) -> int:
    return round(chars / 4)


def _clock(at: str | None) -> str:
    return at[11:19] if at else "--:--:--"


def _ms(call: Call) -> str:
    return f", {call.ms} ms" if call.ms is not None else ""


def _guidance(call: Call, seen: set[tuple[str, str]]) -> str:
    """The rules shown on a reply, marked first time or again in this session."""
    if call.reply is None or not call.reply.guidance:
        return ""
    names: list[str] = []
    for ident, version, chars in call.reply.guidance:
        key = (call.session or "", ident)
        names.append(f"`{ident}` v{version} ({chars} chars, {'again' if key in seen else 'first'})")
        seen.add(key)
    return "- guidance: " + "; ".join(names)


def _full(value: object) -> str:
    text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
    return text if len(text) <= FULL_LIMIT else text[:FULL_LIMIT] + " ..."


def _call_lines(
    call: Call, previous: Call | None, seen: set[tuple[str, str]], full: bool
) -> list[str]:
    reply = call.reply
    lines = [f"### {call.n}. `{call.tool}` at {_clock(call.at)}{_ms(call)}"]
    args = _full(call.args) if full else shape(call.args)
    lines.append(f"- call: `{args}`" if call.args else "- call: no arguments")
    if call.session is None and call.tool not in ("start", "guide", "doctor"):
        lines.append("- **no session given**")
    if reply is None:
        lines.append("- reply: none in the transcript")
        return lines
    body = _full(reply.raw) if full else redact_reply(reply)[:SHAPE_LIMIT]
    lines.append(f"- reply: {body}")
    lines.append(f"- size: {reply.chars} chars, about {_tokens(reply.chars)} tokens")
    if guidance := _guidance(call, seen):
        lines.append(guidance)
    if previous and previous.reply and previous.reply.code and previous.tool == call.tool:
        outcome = "worked" if reply.code is None else f"failed again ({reply.code})"
        lines.append(
            f"- **retry** of the call that failed with `{previous.reply.code}`; it {outcome}"
        )
    return lines


def _said_lines(said: Said, full: bool) -> list[str]:
    low = said.text.lower()
    hits = [p for p in COMPLAINTS if p in low]
    if not hits:
        return []
    shown = _full(said.text) if full else f"{len(said.text)} chars, not shown"
    return [f"### agent to owner at {_clock(said.at)}", f"- said (matched {hits[0]!r}): {shown}"]


def _outside_lines(other: Outside, last_error: Call | None) -> list[str]:
    what = ", ".join(other.patterns) or "no command"
    after = ""
    if last_error and last_error.reply:
        after = f"**work-around** after `{last_error.tool}` failed with `{last_error.reply.code}`: "
    return [f"### outside Chamberlain at {_clock(other.at)}", f"- {after}`{other.tool}`: {what}"]


def render(transcript: Transcript, *, full: bool = False, only_session: str | None = None) -> str:
    """The page. `only_session` keeps the stretch of the transcript where that session was used."""
    events = transcript.events
    if only_session:
        marks = [
            i for i, e in enumerate(events) if isinstance(e, Call) and e.session == only_session
        ]
        events = events[marks[0] : marks[-1] + 1] if marks else []
    calls = [e for e in events if isinstance(e, Call)]
    errors = sum(1 for c in calls if c.reply and c.reply.code)
    sessions = sorted({c.session for c in calls if c.session})
    page = [
        f"# Agent's-eye view: {transcript.agent} {transcript.path.name}",
        "",
        f"{'FULL, contains mail' if full else 'Redacted: shapes, codes and sizes only'}. "
        f"{len(calls)} Chamberlain calls, {errors} errors, "
        f"sessions: {', '.join(sessions) or 'none'}.",
        "",
    ]
    seen: set[tuple[str, str]] = set()
    previous: Call | None = None
    last_error: Call | None = None
    for event in events:
        if isinstance(event, Call):
            page += [*_call_lines(event, previous, seen, full), ""]
            previous = event
            last_error = event if event.reply and event.reply.code else None
        elif isinstance(event, Outside):
            page += [*_outside_lines(event, last_error), ""]
        elif lines := _said_lines(event, full):
            page += [*lines, ""]
    return "\n".join(page).rstrip() + "\n"
