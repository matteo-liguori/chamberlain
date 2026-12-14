"""Run one scenario: build its world, let the scheduler's own code run the pass, judge it.

Nothing here talks to a real account: the data root is new, outside the checkout, and its
sources are the stored fake world (`world.py`). The pass is planned, staged and prompted by the
core exactly as a scheduled one is; only the agent's command line is narrowed to the scenario's
own tool server and no other tool.
"""

import json
import re
import shutil
import subprocess
import sys
import time
import tomllib
from collections.abc import Callable
from contextlib import closing
from pathlib import Path
from typing import Any

import chamberlain
import chamberlain_dev
from chamberlain.agents import CODEX_MODEL
from chamberlain.dataroot import AGENTS_DIR
from chamberlain.ports.clock import SystemClock
from chamberlain.procflags import NO_WINDOW
from chamberlain.schema.errors import ChamberlainError, ErrorCode
from chamberlain.surface.agent import dispatch, transcript
from chamberlain.surface.agent.claude import (
    CLAUDE_EFFORT,
    RULES,
    TURN_TIMEOUT,
    ClaudeRunner,
    allowed_tools,
)
from chamberlain.surface.agent.codex import CODEX_EFFORT, CodexAdapter, codex_exe
from chamberlain.surface.agent.days import DayChats
from chamberlain.surface.agent.jsonl import decode, json_object
from chamberlain.wiring.app import run_tick
from chamberlain.wiring.startup import open_app
from chamberlain_dev.agentview import friction, reader, view
from chamberlain_dev.scenarios import world
from chamberlain_dev.scenarios.catalogue import Ran, Scenario, approve_held_drafts, waiting_drafts

DEFAULT_MODELS = {"claude": "claude-sonnet-5-5", "codex": CODEX_MODEL}
TURN_BUDGET_USD = "1.50"
"""What one turn may spend before the CLI stops it."""


class Turns(ClaudeRunner):
    """The pass's turns as `dispatch` drives them, each followed by the scripted owner's move."""

    kind = "claude"

    def __init__(self) -> None:
        super().__init__()
        self.sessions: list[str] = []
        self.after_turn: Callable[[], None] = lambda: None

    def run_turn(
        self, data_root: Path, session_id: str, prompt: str, *, first: bool, name: str | None
    ) -> None:
        if session_id not in self.sessions:
            self.sessions.append(session_id)
        try:
            self.play(data_root, session_id, prompt, first=first, name=name)
        finally:
            self.after_turn()

    def play(
        self, data_root: Path, session_id: str, prompt: str, *, first: bool, name: str | None
    ) -> None:
        super().run_turn(data_root, session_id, prompt, first=first, name=name)

    def transcript(self) -> Path | None:
        """The pass's transcript: a pass is one day session."""
        return transcript.find(self.sessions[0]) if self.sessions else None

    def tokens(self, path: Path) -> dict[str, int]:
        return _tokens(path)

    def forget(self, path: Path, root: Path) -> None:
        _forget_project_folder(path, root / AGENTS_DIR / "claude")


def _server(root: Path) -> dict[str, Any]:
    """The scenario's own tool server, on the stored fake world under `root`."""
    python = Path(sys.executable).with_name("python.exe")
    paths = [Path(m.__file__ or "").parents[1] for m in (chamberlain, chamberlain_dev)]
    return {
        "command": (python if python.is_file() else Path(sys.executable)).as_posix(),
        "args": ["-m", "chamberlain_dev.scenarios.server", "--data", root.as_posix()],
        "env": {"PYTHONPATH": ";".join(str(p) for p in paths)},
    }


class ClaudeTurns(Turns):
    """Headless Claude with the scenario's tool server and nothing else: no built-in tool, no
    browser, no skill, none of the owner's settings or other servers, and no bypassed permission."""

    def __init__(self, root: Path, model: str) -> None:
        super().__init__()
        self._root, self._model = root, model

    def arguments(
        self, folder: Path, session_id: str, *, first: bool, name: str | None
    ) -> list[str]:
        config = self._root.parent / "agent-mcp.json"
        server = _server(self._root)
        config.write_text(json.dumps({"mcpServers": {"chamberlain": server}}), encoding="utf-8")
        flags = ["-p", "--output-format", "json", "--model", self._model, "--effort", CLAUDE_EFFORT]
        flags += ["--no-chrome"]
        flags += ["--strict-mcp-config", "--mcp-config", str(config), "--tools", ""]
        flags += ["--disable-slash-commands", "--setting-sources", "project"]
        flags += ["--permission-mode", "dontAsk", "--allowedTools", allowed_tools()]
        flags += ["--max-budget-usd", TURN_BUDGET_USD]
        return flags + (["--session-id", session_id] if first else ["--resume", session_id])


CODEX_OFF = [
    "apps",
    "plugins",
    "remote_plugin",
    "shell_tool",
    "view_image",
    "image_generation",
    "browser_use",
    "browser_use_external",
    "in_app_browser",
    "computer_use",
    "hooks",
    "memories",
]
"""Codex features that would reach past the scenario's server: the account's linked apps,
plugins, the shell, files, images, browsers, the computer, hooks and memories. What stays is
code mode's `exec` (which calls the offered tools), waiting, asking the user, and the
collaboration tools, which the model's catalogue turns on whatever the features say (whether a
sub-agent keeps these overrides is unchecked)."""


def codex_command(
    executable: Path, model: str, server: dict[str, Any], owner_config: str, thread: str | None
) -> list[str]:
    """One `codex exec` turn (a `resume` of `thread` after the first) that reaches only `server`.

    The owner's `config.toml` is not loaded, so none of its servers start: a `-c` merges into a
    table rather than replacing it, so a live `chamberlain` entry's `cwd`, `env` or `env_vars`
    would otherwise survive. (Switching a server off by name is no help: with the file unloaded,
    an entry without a command makes Codex refuse to start.) Every plugin it names is switched
    off by name as well, since a plugin is installed outside the file, and so is every feature
    that reaches past the server. The owner's skills and approved commands stay out of the
    prompt."""
    owner = tomllib.loads(owner_config)
    overrides: dict[str, object] = {
        "model_reasoning_effort": CODEX_EFFORT,
        "sandbox_mode": "read-only",
        "approval_policy": "never",
        "web_search": "disabled",
        "notify": [],
        "skills.include_instructions": False,
        **{f"features.{feature}": False for feature in CODEX_OFF},
        **{f"plugins.{json.dumps(plugin)}.enabled": False for plugin in owner.get("plugins", {})},
        "mcp_servers.chamberlain.command": server["command"],
        "mcp_servers.chamberlain.args": server["args"],
        "mcp_servers.chamberlain.env.PYTHONPATH": server["env"]["PYTHONPATH"],
        "mcp_servers.chamberlain.default_tools_approval_mode": "approve",
        "mcp_servers.chamberlain.required": True,
    }
    command = [str(executable), "exec", *(["resume"] if thread else [])]
    command += ["--json", "--skip-git-repo-check", "--ignore-user-config", "--ignore-rules"]
    command += ["--model", model]
    for key, value in overrides.items():
        command += ["-c", f"{key}={json.dumps(value)}"]
    return [*command, *([thread] if thread else []), "-"]


class CodexTurns(Turns):
    """`codex exec` with the scenario's tool server and nothing else (`codex_command`). Its first
    turn starts a thread; each later turn of the session resumes it."""

    kind = "codex"

    def __init__(self, root: Path, model: str) -> None:
        super().__init__()
        self._root, self._model = root, model
        self.threads: dict[str, str] = {}
        """Each day session's Codex thread."""

    def require_login(self) -> None:
        CodexAdapter().require_login()

    def has_session(self, session_id: str) -> bool:
        return session_id in self.threads

    def play(
        self, data_root: Path, session_id: str, prompt: str, *, first: bool, name: str | None
    ) -> None:
        folder = data_root / AGENTS_DIR / "codex"
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "AGENTS.md").write_text(RULES, encoding="utf-8")
        owner = CodexAdapter().home / "config.toml"
        owner_config = owner.read_text(encoding="utf-8") if owner.is_file() else ""
        thread = self.threads.get(session_id)
        command = codex_command(codex_exe(), self._model, _server(self._root), owner_config, thread)
        try:
            result = subprocess.run(
                command,
                cwd=folder,
                input=prompt,
                capture_output=True,
                encoding="utf-8",
                errors="replace",
                timeout=TURN_TIMEOUT,
                check=False,
                creationflags=NO_WINDOW,
            )
        except subprocess.TimeoutExpired:
            raise ChamberlainError(
                ErrorCode.OPERATION_UNCERTAIN, "Codex did not finish the turn in time."
            ) from None
        for line in result.stdout.splitlines():
            event = decode(line.encode())
            if event.get("type") == "thread.started" and thread is None:
                self.threads[session_id] = thread = str(event.get("thread_id"))
        if result.returncode or thread is None:
            raise ChamberlainError(
                ErrorCode.OPERATION_UNCERTAIN, f"The Codex turn failed: {result.stderr[-500:]}"
            )

    def transcript(self) -> Path | None:
        thread = self.threads.get(self.sessions[0]) if self.sessions else None
        found = CodexAdapter().thread(thread) if thread else None
        return found.path if found else None

    def tokens(self, path: Path) -> dict[str, int]:
        """Input (cached included) and output tokens, once per model response."""
        seen: dict[str, dict[str, object]] = {}
        for line in path.read_bytes().splitlines():
            row = json_object(decode(line).get("payload"))
            if (response := row.get("response_id")) and (usage := json_object(row.get("usage"))):
                seen[str(response)] = usage
        return {
            kind: sum(n for u in seen.values() if isinstance(n := u.get(f"{kind}_tokens"), int))
            for kind in ("input", "output")
        }

    def forget(self, path: Path, root: Path) -> None:
        """Delete the thread, so it is in neither the owner's Codex history nor his friction
        report (the copy kept in the results holds the same lines)."""
        subprocess.run(
            [str(codex_exe()), "delete", "--force", self.threads[self.sessions[0]]],
            capture_output=True,
            timeout=60,
            check=False,
            creationflags=NO_WINDOW,
        )
        path.unlink(missing_ok=True)


def _tokens(path: Path) -> dict[str, int]:
    """Input (cached or not) and output tokens the model reported, once per message."""
    seen: dict[str, dict[str, int]] = {}
    for line in path.read_bytes().splitlines():
        message = json_object(json_object(decode(line)).get("message"))
        usage = json_object(message.get("usage"))
        if message.get("id") and usage:
            seen[str(message["id"])] = {k: v for k, v in usage.items() if isinstance(v, int)}
    total = {"input": 0, "output": 0}
    for usage in seen.values():
        total["output"] += usage.get("output_tokens", 0)
        total["input"] += sum(v for k, v in usage.items() if k.startswith(("input", "cache")))
    return total


def _forget_project_folder(path: Path, cwd: Path) -> None:
    """Remove the transcript's own project folder, so the owner's real friction report does not
    count a scenario (the copy kept in the results holds the same lines)."""
    if path.parent.name.startswith(re.sub(r"[^A-Za-z0-9]", "-", str(cwd))[:60]):
        shutil.rmtree(path.parent, ignore_errors=True)


def run(scenario: Scenario, turns: Turns, out: Path, label: str) -> dict[str, Any]:
    """One run of a scenario in `out`. Returns, and writes, its result."""
    root = out / "root"
    world.build(
        root, lambda provider: scenario.seed(provider, SystemClock().now()), scenario.profile
    )
    sent = {"agent": 0, "owner": 0}
    waiting: list[Any] = []

    def owner() -> None:
        before = len(world.load(root).world.submissions)
        sent["agent"] += before - sent["owner"]
        with closing(open_app(root, sources=world.router(root))) as app:
            waiting.extend(waiting_drafts(app.context))
            if scenario.owner_approves:
                approve_held_drafts(app)
        sent["owner"] = len(world.load(root).world.submissions)

    turns.after_turn = owner
    problem = None
    started = time.monotonic()
    with closing(open_app(root, sources=world.router(root))) as app:
        if scenario.prepare:
            scenario.prepare(app)
        run_tick(app)
        days = DayChats(None, CodexAdapter(), claude=turns)
        status = dispatch.tick(app.context, days)
    if status is None or status.get("state") not in ("started",):
        problem = f"the pass did not run: {status}"
    result: dict[str, Any] = {
        "scenario": scenario.name,
        "label": label,
        "problem": problem,
        "seconds": round(time.monotonic() - started),
    }
    with closing(open_app(root, sources=world.router(root))) as app:
        ran = Ran(app.context, world.load(root).world, sent["agent"], waiting)
        checks = scenario.checks(ran)
    result["checks"] = [{"name": c.name, "ok": c.ok, "detail": c.detail} for c in checks]
    result.update(_measure(turns, root, out))
    (out / "result.json").write_text(json.dumps(result, indent=1), encoding="utf-8")
    return result


def _measure(turns: Turns, root: Path, out: Path) -> dict[str, Any]:
    """The agent's view, the friction counts and the sizes, from its transcript and the store.
    A pass is one day session, so one transcript."""
    path = turns.transcript()
    if path is None:
        return {"transcript": None}
    shutil.copy(path, out / "transcript.jsonl")
    parsed = reader.read_transcript(turns.kind, out / "transcript.jsonl")
    tokens = turns.tokens(path)
    turns.forget(path, root)
    unexplained = reader.attach(parsed.calls, reader.load_rows(root, "0"))
    counts = friction.collect([parsed], unexplained)
    (out / "view.md").write_text(view.render(parsed), encoding="utf-8")
    (out / "friction.md").write_text(friction.render(counts, out.name), encoding="utf-8")
    sizes: dict[str, list[int]] = {"start": [], "next": []}
    for call in parsed.calls:
        if call.tool in sizes and call.reply:
            sizes[call.tool].append(call.reply.chars)
    return {
        "calls": len(parsed.calls),
        "errors": dict(counts.errors),
        "retries": sum(counts.retries.values()),
        "workarounds": sum(counts.outside.values()),
        "lost_sessions": sum(n for k, n in counts.errors.items() if "session.required" in k),
        "start_chars": sum(sizes["start"]),
        "next_chars": sum(sizes["next"]),
        "next_calls": len(sizes["next"]),
        "tokens": tokens,
    }


def stamp_label() -> str:
    return SystemClock().now().strftime("%Y%m%d-%H%M")
