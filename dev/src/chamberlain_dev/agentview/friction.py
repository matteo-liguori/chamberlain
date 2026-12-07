"""The friction report: where the agent struggled, counted across transcripts and `tool_calls`.

Counts only, never content. Transcript calls are the main source; `tool_calls` rows that no
transcript explains (the transcript is gone, or another client made the call) are counted too,
so errors reach back as far as the table does.
"""

import json
import sqlite3
from collections import Counter
from dataclasses import dataclass, field
from functools import cache
from typing import cast

from chamberlain.attention.rules import load_rules
from chamberlain_dev.agentview.reader import Call, Outside, Said, Transcript
from chamberlain_dev.agentview.view import COMPLAINTS, shape

LARGE_REPLY = 8_000
"""Characters above which a reply is listed as large."""
TOP = 5
NO_SESSION_NEEDED = ("start", "guide", "doctor")


@cache
def error_rules() -> frozenset[str]:
    """The rules that warn about an error (their trigger is an error code or category). Others
    may ride on an error reply without having anything to do with it."""
    return frozenset(rule.id for rule in load_rules() if "error" in rule.when)


@dataclass
class Friction:
    """Every count, keyed by short strings; `examples` holds one argument shape per error line."""

    calls: Counter[str] = field(default_factory=Counter[str])
    errors: Counter[str] = field(default_factory=Counter[str])
    generic: Counter[str] = field(default_factory=Counter[str])
    retries: Counter[str] = field(default_factory=Counter[str])
    retries_worked: Counter[str] = field(default_factory=Counter[str])
    repeats: Counter[str] = field(default_factory=Counter[str])
    outside: Counter[str] = field(default_factory=Counter[str])
    guidance_fired: Counter[str] = field(default_factory=Counter[str])
    guidance_ignored: Counter[str] = field(default_factory=Counter[str])
    starts_per_file: list[int] = field(default_factory=lambda: [])
    large: list[tuple[int, str]] = field(default_factory=lambda: [])
    stages: Counter[str] = field(default_factory=Counter[str])
    complaints: int = 0
    unexplained_rows: int = 0
    no_session: int = 0
    files: int = 0
    examples: dict[str, str] = field(default_factory=lambda: {})

    def as_counts(self) -> dict[str, object]:
        """Everything but the examples and the list of sizes: what `--save` stores."""
        return {
            k: (dict(cast(Counter[str], v)) if isinstance(v, Counter) else v)
            for k, v in self.__dict__.items()
            if k not in ("examples", "large")
        }


def _line(call: Call) -> str:
    reply = call.reply
    code = reply.code if reply and reply.code else "ok"
    return f"{call.tool} {code}" + (f" @{reply.field}" if reply and reply.field else "")


def _scan(transcript: Transcript, out: Friction, since: str | None) -> None:
    last: Call | None = None
    seen_args: set[str] = set()
    shown: set[tuple[str | None, str]] = set()
    started: set[str] = set()
    report_next = report_kept = False
    after_error = False
    out.files += 1
    out.starts_per_file.append(sum(1 for c in transcript.calls if c.tool == "start"))
    for event in transcript.events:
        if since and event.at and event.at < since:
            continue
        if isinstance(event, Said):
            out.complaints += any(p in event.text.lower() for p in COMPLAINTS)
        elif isinstance(event, Outside):
            for pattern in event.patterns or (event.tool,):
                out.outside[pattern] += after_error
        else:
            _call(event, last, out, seen_args, shown, started)
            if event.tool == "next" and event.reply and event.reply.stage == "report":
                report_next = True
            keeps_report = str(event.args.get("owner", "")).startswith("run_")
            kept = event.reply is not None and event.reply.ok
            report_kept = report_kept or (event.tool == "keep" and keeps_report and kept)
            after_error = bool(event.reply and event.reply.code)
            last = event
    if report_next and not report_kept:
        out.stages["report stage reached, no report kept under a run"] += 1


def _call(
    call: Call,
    last: Call | None,
    out: Friction,
    seen_args: set[str],
    shown: set[tuple[str | None, str]],
    started: set[str],
) -> None:
    reply = call.reply
    out.calls[call.tool] += 1
    if call.session is None and call.tool not in NO_SESSION_NEEDED:
        out.no_session += 1
    if reply is None:
        return
    if reply.code:
        out.errors[_line(call)] += 1
        out.generic[_line(call)] += reply.generic
        out.examples.setdefault(_line(call), shape(call.args))
    if reply.chars >= LARGE_REPLY:
        out.large.append((reply.chars, call.tool))
    if last and last.reply and last.reply.code and last.tool == call.tool:
        out.retries[_line(last)] += 1
        out.retries_worked[_line(last)] += reply.code is None
    elif call.tool not in ("next", "start"):
        key = call.tool + json.dumps(call.args, sort_keys=True, default=str)
        out.repeats[call.tool] += key in seen_args
        seen_args.add(key)
    if last and last.reply and last.reply.code and last.reply.guidance and last.tool == call.tool:
        for ident, _, _ in last.reply.guidance:
            if ident not in error_rules():
                continue
            out.guidance_fired[ident] += 1
            out.guidance_ignored[ident] += reply.code == last.reply.code
    stage = reply.stage
    if call.tool == "next" and stage:
        if reply.stage_complete and not reply.work and stage not in started:
            out.stages[f"{stage}: complete on its first `next`, nothing offered"] += 1
        started.add(stage)


def collect(
    transcripts: list[Transcript], unexplained: list[sqlite3.Row], since: str | None = None
) -> Friction:
    out = Friction()
    for transcript in transcripts:
        _scan(transcript, out, since)
    for row in unexplained:
        out.calls[row["tool"]] += 1
        out.unexplained_rows += 1
        if row["error_code"]:
            where = f" @{row['error_field']}" if row["error_field"] else ""
            out.errors[f"{row['tool']} {row['error_code']}{where}"] += 1
        if row["reply_chars"] >= LARGE_REPLY:
            out.large.append((row["reply_chars"], row["tool"]))
    return out


def _table(title: str, rows: list[tuple[str, ...]], head: tuple[str, ...]) -> list[str]:
    if not rows:
        return [f"## {title}", "", "None.", ""]
    lines = [f"## {title}", "", "| " + " | ".join(head) + " |", "|" + " --- |" * len(head)]
    lines += ["| " + " | ".join(row) + " |" for row in rows]
    return [*lines, ""]


def render(f: Friction, days: str) -> str:
    total = sum(f.calls.values())
    lost = sum(n for k, n in f.errors.items() if " session.required" in f" {k}")
    page = [
        f"# Agent friction, {days}",
        "",
        f"{total} Chamberlain calls in {f.files} transcripts"
        f" ({f.unexplained_rows} known only from `tool_calls`); {sum(f.errors.values())} errors,"
        f" {lost} lost sessions (`session.required`), {f.no_session} calls named no session.",
        "",
    ]
    page += _table(
        "Errors by tool, code and field",
        [(k, str(n), str(f.generic[k])) for k, n in f.errors.most_common()],
        ("error", "count", "generic fix"),
    )
    page += _table(
        "Retries after an error",
        [(k, str(n), str(f.retries_worked[k])) for k, n in f.retries.most_common()],
        ("failed call", "retried", "retry worked"),
    )
    page += _table(
        "Same call made twice (not `next` or `start`)",
        [(k, str(n)) for k, n in f.repeats.most_common() if n],
        ("tool", "repeats"),
    )
    page += _table(
        "Outside Chamberlain (work-arounds)",
        [(k, str(n)) for k, n in f.outside.most_common(10) if n],
        ("what", "times, after a Chamberlain error and before the next call"),
    )
    page += _table(
        "Guidance that fired on an error and the error came back",
        [(k, str(n), str(f.guidance_ignored[k])) for k, n in f.guidance_fired.most_common() if n],
        ("rule", "fired", "same error next"),
    )
    page += _table(
        f"Replies of {LARGE_REPLY}+ characters",
        [(tool, str(size)) for size, tool in sorted(f.large, reverse=True)[:TOP]],
        ("tool", "chars"),
    )
    starts = Counter(f.starts_per_file)
    page += _table(
        "Stages that ended oddly, starts and complaints",
        [(k, str(n)) for k, n in f.stages.items()]
        + [(f"transcripts with {k} `start` calls", str(n)) for k, n in sorted(starts.items())]
        + [("agent told the owner a tool let it down", str(f.complaints))],
        ("signal", "count"),
    )
    return "\n".join(page)


def draft(f: Friction, days: str, top: int = 5) -> str:
    """The top findings as entries in the form of `docs/open-questions.md`."""
    entries: list[tuple[int, str]] = []
    for key, n in f.errors.items():
        generic = f" {f.generic[key]} had only the stock fix text." if f.generic[key] else ""
        retried = (
            f" Retried {f.retries[key]} times, {f.retries_worked[key]} worked."
            if f.retries[key]
            else ""
        )
        example = f" Example call shape: `{f.examples[key]}`." if key in f.examples else ""
        entries.append((n, f"- `{key}` failed {n} times in {days}.{generic}{retried}{example}"))
    for pattern, n in f.outside.items():
        if n:
            text = f"- After a Chamberlain error the agent ran `{pattern}` {n} times in {days}."
            entries.append((n, text + " Should a tool cover it?"))
    for note, n in f.stages.items():
        entries.append((n, f"- Stage signal in {days}: {note} ({n} times)."))
    entries.sort(key=lambda e: -e[0])
    return "\n".join(text for _, text in entries[:top]) or "Nothing to draft."
