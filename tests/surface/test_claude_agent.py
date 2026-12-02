"""The Claude pass agent: its command line, its failures, the profile switch and the dispatch."""

import json
import subprocess
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest

from chamberlain.app.wiring import run_tick
from chamberlain.connections import load_connections, open_app
from chamberlain.connections.load import set_agent
from chamberlain.dataroot import AGENTS_DIR
from chamberlain.memory.sweeper import DATA_ROOT_LAYOUT, NEVER_SCANNED
from chamberlain.ports.clock import ManualClock
from chamberlain.runs import repo
from chamberlain.runs.schedule import pass_opening
from chamberlain.schema.errors import ChamberlainError, ErrorCode
from chamberlain.store.db import transaction
from chamberlain.surface.agent import claude, claude_days, dispatch, transcript
from chamberlain.surface.agent.claude import ClaudeRunner
from chamberlain.surface.agent.codex import CodexAdapter
from chamberlain.surface.agent.days import DayChats
from chamberlain.surface.viewer.chat_api import ChatAPI

DAY = "2026-01-05"


def _fake_run(monkeypatch: pytest.MonkeyPatch, stdout: str, code: int = 0) -> list[dict[str, Any]]:
    calls: list[dict[str, Any]] = []

    def run(args: list[str], **options: Any) -> subprocess.CompletedProcess[str]:
        calls.append({"args": args, **options})
        return subprocess.CompletedProcess(args, code, stdout, "")

    monkeypatch.setattr(claude.subprocess, "run", run)
    return calls


def test_a_turn_runs_in_auto_mode_with_the_chamberlain_server_and_never_bypasses_permissions(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A pass agent that silently bypassed permissions, or lost the Chamberlain server, would be
    # wrong in a way that ordinary runs accept.
    calls = _fake_run(monkeypatch, json.dumps({"is_error": False, "result": "ok"}))
    runner = ClaudeRunner(executable=tmp_path / "claude.exe")
    session = str(uuid4())
    runner.run_turn(tmp_path, session, "Do the pass.", first=True, name="Mail check 05/01/2026")
    runner.run_turn(tmp_path, session, "Next stage.", first=False, name=None)

    created, resumed = calls
    folder = tmp_path / AGENTS_DIR / "claude"
    for call in calls:
        args = call["args"]
        assert args[args.index("--permission-mode") + 1] == claude.CLAUDE_PERMISSION_MODE == "auto"
        assert not any("bypass" in a.lower() or "skip" in a.lower() for a in args)
        assert args[args.index("--mcp-config") + 1] == str(folder / "mcp.json")
        assert call["cwd"] == folder
        assert "--strict-mcp-config" not in args
        assert call["input"] in ("Do the pass.", "Next stage.")
        allowed = args[args.index("--allowedTools") + 1].split(",")
        assert allowed
        assert all(tool.startswith("mcp__chamberlain__") for tool in allowed)
    assert created["args"][-4:] == ["--session-id", session, "--name", "Mail check 05/01/2026"]
    assert resumed["args"][-2:] == ["--resume", session]
    servers = json.loads((folder / "mcp.json").read_text(encoding="utf-8"))["mcpServers"]
    assert list(servers) == ["chamberlain"]
    assert servers["chamberlain"]["args"][-2:] == ["--data", tmp_path.as_posix()]
    assert "purpose: interactive" in (folder / "CLAUDE.md").read_text(encoding="utf-8")


@pytest.mark.parametrize(
    ("reply", "code"),
    [
        (
            {"is_error": True, "result": "Not logged in · Please run /login"},
            "source.sign_in_needed",
        ),
        ({"is_error": True, "result": "5-hour usage limit reached"}, "source.unavailable"),
        ({"is_error": True, "result": "mail text"}, "operation.uncertain"),
    ],
)
def test_a_failed_turn_tells_the_owner_what_to_do_without_repeating_the_model(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, reply: dict[str, object], code: str
) -> None:
    _fake_run(monkeypatch, json.dumps(reply), 1)
    with pytest.raises(ChamberlainError) as caught:
        ClaudeRunner(executable=tmp_path / "claude").run_turn(
            tmp_path, str(uuid4()), "go", first=False, name=None
        )
    assert caught.value.code.value == code
    assert str(reply["result"]) not in caught.value.message


def test_the_newest_complete_bundled_copy_wins_over_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def bundled(version: str, *, complete: bool = True) -> Path:
        exe = tmp_path / "Claude-Data/p/claude-code" / version / "abc" / claude_name()
        exe.parent.mkdir(parents=True)
        if complete:
            exe.touch()
        return exe

    def claude_name() -> str:
        return "claude.exe" if claude.sys.platform == "win32" else "claude"

    bundled("2.1.99")
    newest = bundled("2.1.330")
    bundled("2.1.1000", complete=False)
    monkeypatch.setattr(claude.shutil, "which", lambda _name: str(tmp_path / "path-claude"))
    assert claude.claude_exe(local_app_data=tmp_path) == newest
    assert claude.claude_exe(local_app_data=tmp_path / "none") == tmp_path / "path-claude"


def test_a_signed_out_cli_names_the_command_to_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _fake_run(monkeypatch, json.dumps({"loggedIn": False}))
    with pytest.raises(ChamberlainError) as caught:
        ClaudeRunner(executable=tmp_path / "claude.exe").require_login()
    assert caught.value.code is ErrorCode.SOURCE_SIGN_IN_NEEDED
    assert "auth login" in caught.value.message


def test_the_agent_folder_is_part_of_the_data_root_layout(tmp_path: Path) -> None:
    # A folder outside the fixed layout is quarantined by the storage sweep (M-25), which would
    # silently remove the agent's rules and tool config.
    top = claude.prepare_folder(tmp_path).relative_to(tmp_path).parts[0]
    assert top in DATA_ROOT_LAYOUT
    assert top in NEVER_SCANNED


def test_claude_is_not_asked_to_title_its_chat_and_codex_still_is() -> None:
    codex = pass_opening("morning", "mail", "UTC", day=DAY, dispatch_token="t")
    other = pass_opening("morning", "mail", "UTC", day=DAY, dispatch_token="t", agent="claude")
    assert "Mail check 05/01/2026" in codex
    assert "set_thread_title" in codex
    assert "set_thread_title" not in other
    assert other.startswith("Do the scheduled morning")


def test_setting_the_agent_keeps_the_owners_comments_and_backs_up(tmp_path: Path) -> None:
    profile = tmp_path / "config" / "connections.yaml"
    profile.parent.mkdir()
    original = "# mine\nversion: 1\ntick:\n  every_minutes: 30  # often\n"
    profile.write_text(original, encoding="utf-8", newline="\n")
    backup = set_agent(tmp_path, "claude")
    assert backup is not None
    assert backup.read_text(encoding="utf-8") == original
    text = profile.read_text(encoding="utf-8")
    assert text.startswith("# mine\n")
    assert "# often" in text
    tick = load_connections(tmp_path).tick
    assert (tick.agent, tick.every_minutes, tick.dispatches) == ("claude", 30, True)
    assert set_agent(tmp_path, "claude") is None
    set_agent(tmp_path, "codex")
    assert load_connections(tmp_path).tick.agent == "codex"


class _Claude(ClaudeRunner):
    """Records the turns; the first one starts the pass as the MCP server would."""

    def __init__(self, root: Path, clock: ManualClock, *, starts: bool) -> None:
        super().__init__(executable=Path("claude"))
        self.root, self.clock, self.starts = root, clock, starts
        self.turns: list[tuple[str, bool, str | None, str]] = []

    def require_login(self) -> None:
        return

    def has_session(self, session_id: str) -> bool:
        return bool(self.turns)

    def run_turn(
        self, data_root: Path, session_id: str, prompt: str, *, first: bool, name: str | None
    ) -> None:
        self.turns.append((session_id, first, name, prompt))
        if len(self.turns) == 1 and self.starts:
            token = prompt.split('scheduled_dispatch "')[1].split('"')[0]
            with closing(open_app(self.root, clock=self.clock)) as app:
                request = {
                    "purpose": "scheduled",
                    "scheduled_day": DAY,
                    "scheduled_dispatch": token,
                }
                assert app.call("start", request).ok


@pytest.mark.parametrize("starts", [True, False])
def test_a_pass_runs_as_turns_in_the_days_session_only_once_the_first_started_it(
    tmp_path: Path, starts: bool
) -> None:
    root = tmp_path / "data"
    profile = root / "config" / "connections.yaml"
    profile.parent.mkdir(parents=True)
    profile.write_text(
        "version: 1\ntimezone: UTC\ntick: {agent: claude}\n"
        "schedules: [{name: morning, kind: mail, at: '09:00'}]\n",
        encoding="utf-8",
    )
    clock = ManualClock(datetime(2026, 1, 5, 8, 58, tzinfo=UTC))
    runner = _Claude(root, clock, starts=starts)
    days = DayChats(None, CodexAdapter(executable=tmp_path / "codex.exe"), claude=runner)
    with closing(open_app(root, clock=clock)) as app:
        assert app.context.dispatch_passes
        assert app.context.agent == "claude"
        run_tick(app)
        clock.advance(minutes=4)
        run_tick(app)
        result = dispatch.tick(app.context, days)
        assert result is not None
        run = repo.run_for_day(app.context.db, "morning", DAY)
        assert run is not None
    session, first, name, prompt = runner.turns[0]
    assert (first, name) == (True, "Mail check 05/01/2026")
    assert "set_thread_title" not in prompt
    if starts:
        assert result["state"] == "started"
        assert result["route"] == "claude"
        assert {t[0] for t in runner.turns} == {session}
        assert all(not t[1] for t in runner.turns[1:])
    else:
        # Later stages are never run for a pass that did not start, and it stays blocked.
        assert result["state"] == ErrorCode.OPERATION_UNCERTAIN.value
        assert len(runner.turns) == 1


def test_a_pass_is_over_when_the_last_thing_in_its_session_is_an_ended_answer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    session = str(uuid4())
    path = tmp_path / ".claude" / "projects" / "folder" / f"{session}.jsonl"
    path.parent.mkdir(parents=True)

    def rows(*extra: dict[str, Any]) -> None:
        start = {
            "type": "assistant",
            "message": {
                "content": [
                    {
                        "type": "tool_use",
                        "name": transcript.START_TOOL,
                        "input": {"scheduled_dispatch": "tok"},
                    }
                ],
                "stop_reason": "tool_use",
            },
        }
        done = {"type": "assistant", "message": {"content": [], "stop_reason": "end_turn"}}
        path.write_text(
            "".join(json.dumps(r) + "\n" for r in (start, done, *extra)), encoding="utf-8"
        )

    monkeypatch.setenv("CHAMBERLAIN_AGENT_HOME", str(tmp_path))
    rows()
    assert transcript.dispatch_turn_ended(session, "tok", "s")
    assert not transcript.dispatch_turn_ended(session, "other", "s")
    rows({"type": "user", "message": {"role": "user", "content": "Stage 2"}})
    assert not transcript.dispatch_turn_ended(session, "tok", "s")


def test_the_chat_shows_what_was_said_not_tool_results_or_thinking(tmp_path: Path) -> None:
    # A tool's result is a `user` record in a Claude transcript; showing it as the owner's own
    # message would put words in their mouth.
    rows: list[dict[str, Any]] = [
        {"type": "user", "message": {"role": "user", "content": "Hello there"}},
        {
            "type": "assistant",
            "message": {"content": [{"type": "thinking", "thinking": "hidden"}]},
        },
        {
            "type": "assistant",
            "message": {
                "content": [
                    {"type": "tool_use", "name": "mcp__chamberlain__start", "input": {}},
                    {"type": "text", "text": "Started."},
                ],
                "stop_reason": "end_turn",
            },
        },
        {
            "type": "user",
            "message": {"content": [{"type": "tool_result", "content": "secret mail"}]},
        },
        {"type": "user", "message": {"content": "<system-reminder>x</system-reminder>"}},
    ]
    path = tmp_path / "s.jsonl"
    body = "".join(json.dumps(r) + chr(10) for r in rows)
    path.write_bytes((body + '{"type": "us').encode())
    items, offset, _ = transcript.read_page(path)
    assert [(i.kind, i.text) for i in items] == [
        ("user", "Hello there"),
        ("tool", "Used start"),
        ("assistant", "Started."),
        ("completion", "Turn completed"),
    ]
    assert offset == len(body.encode())


def test_a_chat_message_is_a_resumed_turn_in_the_days_session_and_waits_for_a_pass(
    tmp_path: Path,
) -> None:
    # Two turns in one Claude session at once would interleave; a message sent while a pass
    # holds the session must be refused, not run.
    root = tmp_path / "data"
    profile = root / "config" / "connections.yaml"
    profile.parent.mkdir(parents=True)
    profile.write_text("version: 1\ntimezone: UTC\ntick: {agent: claude}\n", encoding="utf-8")
    clock = ManualClock(datetime(2026, 1, 5, 10, 0, tzinfo=UTC))
    runner = _Claude(root, clock, starts=False)
    api = ChatAPI(
        DayChats(None, CodexAdapter(executable=tmp_path / "codex.exe"), claude=runner),
        spawn=lambda work: work(),
    )
    with closing(open_app(root, clock=clock)) as app:
        ctx = app.context
        with pytest.raises(ChamberlainError) as none_yet:
            api.post(ctx, {"text": "hello"})
        assert none_yet.value.code is ErrorCode.SOURCE_UNAVAILABLE
        with transaction(ctx.db):
            session = claude_days.session_for(ctx, clock.now().date())
        runner.turns.append((session, True, None, "earlier"))  # the session exists
        reply = api.post(ctx, {"text": "hello"})
        assert reply["thread"] == session
        assert runner.turns[-1] == (session, False, None, "hello")
        assert api.read(ctx, None, None)["delivery"]["state"] == "seen"
        with transaction(ctx.db):
            ctx.db.execute(
                "INSERT INTO sessions (handle, purpose, started_at, last_seen_at, ended_at) "
                "VALUES ('ses_pass', 'scheduled', '2026-01-05T09:00:00Z', "
                "'2026-01-05T09:30:00Z', NULL)"
            )
        with pytest.raises(ChamberlainError) as busy:
            api.post(ctx, {"text": "again"})
        assert busy.value.code is ErrorCode.SOURCE_BUSY


def test_switching_agents_releases_a_pass_queued_to_the_old_chat(tmp_path: Path) -> None:
    """Otherwise the old agent's queued claim blocks every new pass: on 2026-12-01 a morning
    pass queued to an out-of-quota Codex chat stopped Claude from taking it."""
    from chamberlain.runs import dispatch as policy
    from chamberlain.runs import dispatch_repo

    root = tmp_path / "data"
    profile = root / "config" / "connections.yaml"
    profile.parent.mkdir(parents=True)
    profile.write_text(
        "version: 1\ntimezone: UTC\ntick: {dispatch_passes: true}\n"
        "schedules: [{name: morning, kind: mail, at: '09:00'}]\n",
        encoding="utf-8",
    )
    clock = ManualClock(datetime(2026, 1, 5, 8, 58, tzinfo=UTC))
    with closing(open_app(root, clock=clock)) as app:
        run_tick(app)
        clock.advance(minutes=4)
        run_tick(app)
        run = repo.run_for_day(app.context.db, "morning", DAY)
        assert run is not None
        with transaction(app.context.db):
            claim = policy.reserve(app.context, run, str(uuid4()))
            dispatch_repo.confirm_queue(app.context.db, claim.token)
        assert policy.active_dispatch(app.context) is not None
        with transaction(app.context.db):
            assert policy.release_for_switch(app.context) == run.handle
        assert policy.active_dispatch(app.context) is None
        with pytest.raises(ChamberlainError):
            policy.validate_start(app.context, claim.token, DAY)
