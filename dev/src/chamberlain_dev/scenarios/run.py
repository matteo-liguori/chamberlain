"""Run one scenario: build its world, let the scheduler's own code run the pass, judge it.

Nothing here talks to a real account: the data root is new, outside the checkout, and its
sources are the stored fake world (`world.py`). The pass is planned, staged and prompted by the
core exactly as a scheduled one is; only the agent's command line is narrowed to the scenario's
own tool server and no other tool.
"""

import json
import re
import shutil
import sys
import time
from collections.abc import Callable
from contextlib import closing
from pathlib import Path
from typing import Any

import chamberlain
import chamberlain_dev
from chamberlain.app.wiring import run_tick
from chamberlain.connections import open_app
from chamberlain.ports.clock import SystemClock
from chamberlain.surface.agent import dispatch, transcript
from chamberlain.surface.agent.claude import CLAUDE_EFFORT, ClaudeRunner, allowed_tools
from chamberlain.surface.agent.codex import CodexAdapter
from chamberlain.surface.agent.days import DayChats
from chamberlain.surface.agent.jsonl import decode, json_object
from chamberlain_dev.agentview import friction, reader, view
from chamberlain_dev.scenarios import world
from chamberlain_dev.scenarios.catalogue import Ran, Scenario, approve_held_drafts, waiting_drafts

DEFAULT_MODEL = "claude-sonnet-5-5"
TURN_BUDGET_USD = "1.50"
"""What one turn may spend before the CLI stops it."""


class Turns(ClaudeRunner):
    """The pass's turns as `dispatch` drives them, each followed by the scripted owner's move."""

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


class ClaudeTurns(Turns):
    """Headless Claude with the scenario's tool server and nothing else: no built-in tool, no
    browser, no skill, none of the owner's settings or other servers, and no bypassed permission."""

    def __init__(self, root: Path, model: str) -> None:
        super().__init__()
        self._root, self._model = root, model

    def arguments(
        self, folder: Path, session_id: str, *, first: bool, name: str | None
    ) -> list[str]:
        python = Path(sys.executable).with_name("python.exe")
        paths = [Path(m.__file__ or "").parents[1] for m in (chamberlain, chamberlain_dev)]
        server = {
            "command": (python if python.is_file() else Path(sys.executable)).as_posix(),
            "args": ["-m", "chamberlain_dev.scenarios.server", "--data", self._root.as_posix()],
            "env": {"PYTHONPATH": ";".join(str(p) for p in paths)},
        }
        config = self._root.parent / "agent-mcp.json"
        config.write_text(json.dumps({"mcpServers": {"chamberlain": server}}), encoding="utf-8")
        flags = ["-p", "--output-format", "json", "--model", self._model, "--effort", CLAUDE_EFFORT]
        flags += ["--no-chrome"]
        flags += ["--strict-mcp-config", "--mcp-config", str(config), "--tools", ""]
        flags += ["--disable-slash-commands", "--setting-sources", "project"]
        flags += ["--permission-mode", "dontAsk", "--allowedTools", allowed_tools()]
        flags += ["--max-budget-usd", TURN_BUDGET_USD]
        return flags + (["--session-id", session_id] if first else ["--resume", session_id])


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
    path = transcript.find(turns.sessions[0]) if turns.sessions else None
    if path is None:
        return {"transcript": None}
    shutil.copy(path, out / "transcript.jsonl")
    parsed = reader.read_transcript("claude", path)
    tokens = _tokens(path)
    _forget_project_folder(path, root / "agents" / "claude")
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
