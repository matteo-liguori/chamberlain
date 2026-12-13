"""`agent-view` and `agent-friction`: what the agent saw, and where it struggled.

Both read the agent's own transcripts (always redacted unless the owner passes `--full` to the
view) and the `tool_calls` table, read-only. `--save` writes under `logs/agent-view/` in the
data root instead of printing.
"""

import argparse
import json
import re
from datetime import timedelta
from pathlib import Path
from typing import TextIO

from chamberlain.domain.timefmt import ts
from chamberlain.ports.clock import SystemClock
from chamberlain.review.homes import agent_homes
from chamberlain.schema.errors import ChamberlainError, ErrorCode
from chamberlain.surface.commands.base import EXIT_OK, Command, rooted
from chamberlain_dev.agentview import friction, reader, view

SAVE_DIR = ("logs", "agent-view")
SESSION_HANDLE = re.compile(r"^ses_[a-z0-9]{8,32}$")


def _view_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "target", nargs="?", default="latest", help="latest, a transcript file, or a session handle"
    )
    parser.add_argument(
        "--full", action="store_true", help="show everything, mail included (for the owner)"
    )
    parser.add_argument("--save", action="store_true", help="write under logs/agent-view/")


def _friction_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--since", default="14d", help="how far back, such as 14d or 48h")
    parser.add_argument("--draft", action="store_true", help="the top findings as open questions")
    parser.add_argument(
        "--save", action="store_true", help="store the counts under logs/agent-view/"
    )


def _window(text: str) -> timedelta:
    match = re.fullmatch(r"(\d{1,4})([dh])", text)
    if not match:
        raise ChamberlainError(
            ErrorCode.REQUEST_INVALID, "--since is a number and d or h, like 14d."
        )
    return timedelta(**{"days" if match[2] == "d" else "hours": int(match[1])})


def _emit(root: Path, name: str, text: str, out: TextIO, save: bool) -> None:
    if not save:
        out.write(text)
        return
    folder = root.joinpath(*SAVE_DIR)
    folder.mkdir(parents=True, exist_ok=True)
    (folder / name).write_text(text, encoding="utf-8")
    out.write(f"Written to {folder / name}\n")


def _resolve(target: str) -> tuple[str, Path, str | None]:
    """(agent, transcript, session to focus on) for a view target."""
    homes = agent_homes()
    if SESSION_HANDLE.match(target):
        # The transcript whose own Chamberlain calls ran in that session, not one that only
        # mentions it (a developer's chat quoting the handle, say).
        for agent, path in reader.find_transcripts(homes):
            if target.encode() in path.read_bytes() and any(
                call.session == target for call in reader.read_transcript(agent, path).calls
            ):
                return agent, path, target
    elif target == "latest":
        for agent, path in reader.find_transcripts(homes):
            return agent, path, None
    elif Path(target).is_file():
        agent = "codex" if "rollout-" in Path(target).name else "claude"
        return agent, Path(target), None
    raise ChamberlainError(
        ErrorCode.REQUEST_UNKNOWN_HANDLE, "No transcript matches that target.", field="target"
    )


@rooted(plain=True)
def _view(root: Path, args: argparse.Namespace, out: TextIO) -> int:
    agent, path, session = _resolve(args.target)
    transcript = reader.read_transcript(agent, path)
    start = ts(SystemClock().now() - timedelta(days=60))
    reader.attach(transcript.calls, reader.load_rows(root, start))
    page = view.render(transcript, full=args.full, only_session=session)
    _emit(root, f"view-{path.stem[-12:]}.md", page, out, args.save)
    return EXIT_OK


@rooted(plain=True)
def _friction(root: Path, args: argparse.Namespace, out: TextIO) -> int:
    window = _window(args.since)
    now = SystemClock().now()
    since = ts(now - window)
    transcripts = [
        reader.read_transcript(agent, path)
        for agent, path in reader.find_transcripts(agent_homes(), now - window)
    ]
    unexplained = reader.load_rows(root, since)
    for transcript in transcripts:
        unexplained = reader.attach(transcript.calls, unexplained)
    found = friction.collect(transcripts, unexplained, since)
    if args.draft:
        out.write(friction.draft(found, args.since) + "\n")
    else:
        _emit(root, "friction.md", friction.render(found, f"last {args.since}"), out, False)
    if args.save:
        folder = root.joinpath(*SAVE_DIR)
        folder.mkdir(parents=True, exist_ok=True)
        counts = json.dumps(found.as_counts(), indent=1, sort_keys=True)
        (folder / f"friction-{since[:10]}.json").write_text(counts, encoding="utf-8")
    return EXIT_OK


COMMANDS: tuple[Command, ...] = (
    Command("agent-view", "the agent's-eye view of one pass", _view, _view_arguments),
    Command("agent-friction", "where the agent struggled", _friction, _friction_arguments),
)
