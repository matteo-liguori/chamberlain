"""Claude Code as the agent that runs the passes: headless turns in a day session.

The harness runs `claude -p` once per stage of a pass. The first stage of a day creates the
session (`--session-id`), every later turn resumes it. The agent works from a folder of its own
under the data root, holding the rules in a CLAUDE.md and the Chamberlain tool server's config;
the repo's CLAUDE.md is developer instructions and must not be what a pass agent reads.
"""

import contextlib
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Final, cast

from chamberlain.agents import CLAUDE_MODEL
from chamberlain.connections.agent_setup import SERVER_NAME, server_command
from chamberlain.dataroot import AGENTS_DIR
from chamberlain.procflags import NO_WINDOW
from chamberlain.schema.errors import ChamberlainError, ErrorCode
from chamberlain.schema.registry import TOOLS
from chamberlain.surface.agent import transcript
from chamberlain.surface.agent.process import run_quiet

CLAUDE_EFFORT = "medium"
CLAUDE_PERMISSION_MODE = "auto"
"""The one Claude policy: the pass turns and the chat box use these. The permission mode is never
`bypassPermissions`: the model's own classifier decides what else runs, and only Chamberlain's
tools are allowed without it."""
TURN_TIMEOUT = 600.0
"""Seconds one turn may take. A pass is several turns; the tick's task allows 30 minutes."""
_COMMAND_TIMEOUT = 20.0
_VERSION: Final = re.compile(r"[0-9]+(?:\.[0-9]+)*")
MCP_FILE: Final = "mcp.json"
RULES_FILE: Final = "CLAUDE.md"

RULES: Final = """\
# Chamberlain agent

You run the owner's mail, calendar, contacts and follow-ups through the Chamberlain tools
(`mcp__chamberlain__*`). Use only Chamberlain for mail, calendar, contacts and follow-ups.

- A scheduled pass prompt gives its own `start` parameters. Follow them exactly.
- For an independent request from the owner in the day chat that needs Chamberlain, begin a fresh
  `start` with `purpose: interactive` and no `resume`.
- When a request settles something material to the live report, read its current text, revise it
  and `keep` it under the live report's run. Relevance is your judgment.
- A new turn does not remember the session. Pass the `session` that this request's `start`
  returned, or call `start` first if you have none. A pass's later stages say how to find theirs.
- Chamberlain's replies say what to do next; follow `next`.
"""


def _version(path: Path) -> tuple[int, ...]:
    if not _VERSION.fullmatch(path.name):
        return ()
    return tuple(int(part) for part in path.name.split("."))


def claude_exe(*, local_app_data: Path | None = None, home: Path | None = None) -> Path:
    """The Claude desktop app's bundled CLI (newest complete copy), then PATH, then the
    per-user install folder."""
    base = local_app_data
    if base is None and sys.platform == "win32" and os.environ.get("LOCALAPPDATA"):
        base = Path(os.environ["LOCALAPPDATA"])
    exe = "claude.exe" if sys.platform == "win32" else "claude"
    if base is not None:
        found: list[tuple[tuple[int, ...], Path]] = []
        with contextlib.suppress(OSError):
            for version in base.glob("Claude-Data/*/claude-code/*"):
                if key := _version(version):
                    found.extend((key, c) for c in sorted(version.glob(f"*/{exe}")) if c.is_file())
        if found:
            return max(found, key=lambda item: item[0])[1]
    if executable := shutil.which(exe):
        return Path(executable)
    local = (home or Path.home()) / ".local" / "bin" / exe
    if local.is_file():
        return local
    raise ChamberlainError(ErrorCode.SOURCE_NOT_CONFIGURED, "The Claude executable was not found.")


def allowed_tools() -> str:
    """Chamberlain's own tools, allowed without a permission prompt. One token."""
    return ",".join(f"mcp__{SERVER_NAME}__{spec.name.value}" for spec in TOOLS)


def _write_if_changed(path: Path, text: str) -> None:
    with contextlib.suppress(OSError):
        if path.read_text(encoding="utf-8") == text:
            return
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="\n")


def prepare_folder(data_root: Path) -> Path:
    """The agent's working folder, with its rules and the Chamberlain server config written
    (and left alone when already right)."""
    folder = data_root / AGENTS_DIR / "claude"
    # The tick runs windowless (pythonw.exe); the server it starts needs real stdio, as Codex's.
    console = Path(sys.executable).with_name("python.exe")
    command = server_command(data_root, console if console.is_file() else None)
    config = {
        "mcpServers": {
            SERVER_NAME: {
                "command": command[0],
                "args": command[1:],
                "env": {"PYTHONPATH": str(Path(__file__).resolve().parents[3])},
            }
        }
    }
    try:
        _write_if_changed(folder / MCP_FILE, json.dumps(config, indent=2) + "\n")
        _write_if_changed(folder / RULES_FILE, RULES)
    except OSError:
        raise ChamberlainError(
            ErrorCode.SOURCE_UNAVAILABLE, "The Claude agent folder could not be written."
        ) from None
    return folder


def turn_arguments(folder: Path, session_id: str, *, first: bool, name: str | None) -> list[str]:
    """Everything after the executable. The prompt goes over stdin, never in the arguments.

    The owner's own Claude Code setup (tools, settings, MCP servers, plugins) is kept: the
    Chamberlain server is added to it, and its tools are allowed outright so they never stall.
    `--chrome` gives the turn the Claude-in-Chrome browser tools, which a headless turn lacks
    without it."""
    arguments = [
        "-p",
        "--chrome",
        "--output-format",
        "json",
        "--model",
        CLAUDE_MODEL,
        "--effort",
        CLAUDE_EFFORT,
        "--permission-mode",
        CLAUDE_PERMISSION_MODE,
        "--mcp-config",
        str(folder / MCP_FILE),
        "--allowedTools",
        allowed_tools(),
    ]
    if first:
        arguments += ["--session-id", session_id]
        if name:
            arguments += ["--name", name]
    else:
        arguments += ["--resume", session_id]
    return arguments


_SIGN_IN = ("not logged in", "please run /login", "invalid api key", "authentication", "oauth")
_LIMIT = ("usage limit", "rate limit", "limit reached", "quota", "overloaded", "credit balance")


def _failure(result: object, terminal: object) -> ChamberlainError:
    """What a failed turn means for the owner. The model's text is only matched, never repeated."""
    text = f"{result} {terminal}".lower()
    if any(word in text for word in _SIGN_IN):
        return ChamberlainError(
            ErrorCode.SOURCE_SIGN_IN_NEEDED,
            "Claude is signed out. Run its `auth login` command from a terminal.",
        )
    if any(word in text for word in _LIMIT):
        return ChamberlainError(
            ErrorCode.SOURCE_UNAVAILABLE,
            "Claude has reached its usage limit. Try again when the limit resets.",
        )
    return ChamberlainError(ErrorCode.OPERATION_UNCERTAIN, "Claude did not confirm the turn.")


class ClaudeRunner:
    """Headless turns. The executable is injectable, so a test can point at a fake."""

    def __init__(self, *, executable: Path | None = None) -> None:
        self._executable = executable

    @property
    def executable(self) -> Path:
        return self._executable if self._executable is not None else claude_exe()

    def arguments(
        self, folder: Path, session_id: str, *, first: bool, name: str | None
    ) -> list[str]:
        """What follows the executable; the developer package's scenario runs narrow it."""
        return turn_arguments(folder, session_id, first=first, name=name)

    def require_login(self) -> None:
        """Distinguish an explicit signed-out status from an unavailable probe."""
        executable = self.executable
        result = run_quiet([str(executable), "auth", "status"], timeout=_COMMAND_TIMEOUT)
        if result is None:
            return
        try:
            status: object = json.loads(result.stdout)
        except ValueError:
            return
        if isinstance(status, dict) and cast(dict[str, object], status).get("loggedIn") is False:
            raise ChamberlainError(
                ErrorCode.SOURCE_SIGN_IN_NEEDED,
                f'Claude is signed out. Run "{executable}" auth login.',
            )

    def has_session(self, session_id: str) -> bool:
        return transcript.find(session_id) is not None

    def run_turn(
        self, data_root: Path, session_id: str, prompt: str, *, first: bool, name: str | None
    ) -> None:
        """One turn in the day's session. Returns when it has finished. A definite failure to
        start (signed out, limit reached, no executable) differs from one that may have run."""
        ident = transcript.session_uuid(session_id)
        if not ident or not prompt.strip() or "\x00" in prompt:
            raise ChamberlainError(ErrorCode.REQUEST_INVALID, "Enter a valid Claude message.")
        folder = prepare_folder(data_root)
        arguments = self.arguments(folder, ident, first=first, name=name)
        try:
            result = subprocess.run(
                [str(self.executable), *arguments],
                cwd=folder,
                input=prompt,
                capture_output=True,
                encoding="utf-8",
                errors="replace",
                timeout=TURN_TIMEOUT,
                check=False,
                creationflags=NO_WINDOW,
            )
        except OSError:
            raise ChamberlainError(
                ErrorCode.SOURCE_UNAVAILABLE, "The Claude CLI could not start."
            ) from None
        except subprocess.TimeoutExpired:
            raise ChamberlainError(
                ErrorCode.OPERATION_UNCERTAIN, "Claude did not finish the turn in time."
            ) from None
        reply: dict[str, object] = {}
        for line in reversed(result.stdout.strip().splitlines()):
            try:
                loaded: object = json.loads(line)
            except ValueError:
                continue
            if isinstance(loaded, dict):
                reply = cast(dict[str, object], loaded)
                break
        if reply.get("is_error") is True or reply.get("terminal_reason") == "api_error":
            raise _failure(reply.get("result"), reply.get("terminal_reason"))
        if result.returncode or not reply:
            raise _failure("", "")
