"""Exercise the scheduled CLI, real day-chat verification and the start token."""

import io
import json
import re
from contextlib import closing
from datetime import UTC, datetime
from functools import partial
from pathlib import Path

import pytest

from chamberlain.connections import open_app
from chamberlain.ports.clock import ManualClock
from chamberlain.runs import dispatch_repo, repo
from chamberlain.runs.models import RunState
from chamberlain.schema.errors import ChamberlainError, ErrorCode
from chamberlain.surface import cli
from chamberlain.surface.agent import app_server, dispatch
from chamberlain.surface.agent.codex import CodexAdapter
from chamberlain.surface.agent.days import DayChats, manual_marker
from chamberlain.surface.viewer import schedule_api

DAY = "2026-01-05"
THREAD = "1b7a82c0-cbf9-415d-8421-c411b1f45100"


class Desktop(CodexAdapter):
    available = False
    queue_attempts = 0

    def ensure_app(self) -> bool:
        return self.available

    def require_login(self) -> None:
        return

    def queue(self, thread_id: str, text: str) -> None:
        assert thread_id == THREAD
        self.queue_attempts += 1
        raise ChamberlainError(ErrorCode.OPERATION_UNCERTAIN, "Queue outcome unknown.")


def _rollout(home: Path, checkout: Path, at: datetime, *, originator: str) -> None:
    path = home / "sessions" / f"rollout-{at:%Y-%m-%dT%H-%M-%S}-{THREAD}.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    rows = [
        {
            "type": "session_meta",
            "payload": {
                "id": THREAD,
                "cwd": str(checkout),
                "timestamp": at.isoformat(),
                "source": "vscode",
                "originator": originator,
            },
        },
        {
            "type": "response_item",
            "payload": {
                "type": "message",
                "role": "user",
                "content": [{"type": "input_text", "text": manual_marker(at.date())}],
            },
        },
    ]
    path.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")


@pytest.mark.parametrize("outcome", ["started", "no_start", "native_uncertain", "probe_failed"])
def test_only_scheduled_tick_falls_back_in_verified_day_chat(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, outcome: str
) -> None:
    root, checkout, home = (tmp_path / name for name in ("data", "checkout", "codex"))
    executable = tmp_path / "codex.exe"
    clock = ManualClock(datetime(2026, 1, 5, 8, 58, tzinfo=UTC))
    opened = clock.now()
    profile = root / "config" / "connections.yaml"
    profile.parent.mkdir(parents=True)
    profile.write_text(
        "version: 1\ntimezone: UTC\ntick: {dispatch_passes: true}\n"
        "schedules: [{name: morning, kind: mail, at: '09:00'}]\n",
        encoding="utf-8",
    )
    codex = Desktop(executable=executable, home=home)
    monkeypatch.setattr(dispatch, "checkout_root", lambda: checkout)
    monkeypatch.setattr(dispatch, "CodexAdapter", lambda: codex)
    monkeypatch.setattr(cli, "open_app", partial(open_app, clock=clock))

    def tick() -> dict[str, str]:
        out = io.StringIO()
        cli.main(["--data", str(root), "tick"], out)
        status: dict[str, str] = json.loads(out.getvalue())["dispatch"]
        return status

    with closing(open_app(root, clock=clock)) as app:
        with pytest.raises(ChamberlainError, match="Manual passes require Codex Desktop"):
            schedule_api.control(
                app.context, {"action": "run_now", "schedule": "morning"}, DayChats(checkout, codex)
            )
        assert repo.run_for_day(app.context.db, "morning", DAY) is None

    turns: list[str] = []

    def private_turn(
        exe: Path, cwd: Path, run_dir: Path, text: str, *, thread_id: str, codex_home: Path
    ) -> None:
        assert (exe, cwd, run_dir, thread_id, codex_home) == (
            executable,
            checkout,
            root / "run",
            THREAD,
            home,
        )
        match = re.search(r'scheduled_dispatch "([0-9a-f]{32})"', text)
        assert match is not None
        token = match[1]
        turns.append(token)
        # The MCP caller opens the same profile independently of the scheduled tick.
        with closing(open_app(root, clock=clock)) as app:
            claim = dispatch_repo.pending(app.context.db)
            assert claim is not None
            assert (claim.token, claim.thread) == (token, THREAD)
            if outcome == "started":
                request = {
                    "purpose": "scheduled",
                    "scheduled_day": DAY,
                    "scheduled_dispatch": token,
                }
                assert app.call("start", request).ok
                assert not app.call("start", request).ok

    monkeypatch.setattr(app_server, "run_remote", private_turn)
    _rollout(home, checkout, opened, originator="codex_cli_rs")
    clock.advance(minutes=2)
    assert tick()["state"] == ErrorCode.SOURCE_UNAVAILABLE.value
    assert turns == []

    _rollout(home, checkout, opened, originator="Codex Desktop")
    if outcome == "probe_failed":

        def unclear_probe() -> bool:
            raise ChamberlainError(ErrorCode.SOURCE_UNAVAILABLE, "Desktop probe failed.")

        monkeypatch.setattr(codex, "ensure_app", unclear_probe)
        assert tick()["message"] == "Desktop probe failed."
        assert turns == []
        assert not codex.queue_attempts
        return

    codex.available = outcome == "native_uncertain"
    result = tick()
    codex.available = False
    if outcome == "started":
        assert result["state"] == "started"
        assert result["route"] == "private"
        with closing(open_app(root, clock=clock)) as app:
            run = repo.get_run(app.context.db, result["run"])
            assert run is not None
            assert run.state is RunState.RUNNING
    else:
        assert result["state"] == ErrorCode.OPERATION_UNCERTAIN.value
        # Even with Desktop unavailable at the next wake, the existing claim blocks a new turn.
        assert tick()["state"] == ErrorCode.OPERATION_UNCERTAIN.value
    assert len(turns) == (0 if outcome == "native_uncertain" else 1)
    assert codex.queue_attempts == (1 if outcome == "native_uncertain" else 0)
