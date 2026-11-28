"""Windows owner notifications through a synthetic scheduled pass and a fake toast boundary."""

from dataclasses import replace
from typing import Any

import pytest
from runs_rig import Rig

from chamberlain.app.context import Context
from chamberlain.app.wiring import run_tick
from chamberlain.connections.model import Connections
from chamberlain.runs import repo
from chamberlain.runs.models import PassKind, RunRow, RunState
from chamberlain.runs.notifications import notify_owner_passes
from chamberlain.runs.schedule import ScheduleSpec, set_schedule


def _ok(rig: Rig, tool: str, **args: Any) -> dict[str, Any]:
    reply = rig.call(tool, **args)
    assert reply["ok"], reply
    return reply["data"]


def _action(rig: Rig, card: str, title: str, *, for_owner: bool) -> str:
    view = _ok(
        rig,
        "card",
        op="add_action",
        card=card,
        action_fields={"title": title, "for_owner": for_owner},
    )["card"]
    return next(str(item["handle"]) for item in view["actions"] if item["title"] == title)


def _start_pass(rig: Rig) -> RunRow:
    set_schedule(rig.ctx, ScheduleSpec("morning", PassKind.MAIL, "08:00", "UTC"))
    rig.clock.advance(hours=2)
    run_tick(rig.app)
    [run] = repo.recent_runs(rig.ctx.db, 1)
    assert rig.start(purpose="scheduled", scheduled_day=run.day)["ok"]
    return run


def _finish_pass(rig: Rig, run: RunRow) -> None:
    _ok(rig, "keep", kind="artifact", owner=run.handle, reason="Pass report", text="Done.")
    run_tick(rig.app)
    finished = repo.get_run(rig.ctx.db, run.handle)
    assert finished is not None
    assert finished.state is RunState.FINISHED


def test_a_completed_pass_announces_its_new_open_asks_once(rig: Rig) -> None:
    assert rig.start()["ok"]
    chat = rig.session
    card = _ok(rig, "card", op="create", fields={"title": "Private card"})["card"]["handle"]
    existing = _action(rig, card, "Existing question", for_owner=True)
    promoted = _action(rig, card, "Prepare a confidential question", for_owner=False)

    run = _start_pass(rig)
    run_session = rig.session
    assert run_session is not None
    _action(rig, card, "New private question", for_owner=True)
    finished = _action(rig, card, "Answer found during the pass", for_owner=True)
    _ok(rig, "card", op="finish_action", action=finished, outcome="Resolved in the pass.")
    for action in (existing, promoted):
        _ok(rig, "card", op="update_action", action=action, action_fields={"for_owner": True})

    rig.session = chat
    _action(rig, card, "Concurrent chat question", for_owner=True)
    rig.session = run_session

    messages: list[tuple[str, str]] = []

    def show(title: str, body: str) -> None:
        messages.append((title, body))

    def standalone_asks(ctx: Context, session: str, started_at: str, finished_at: str) -> int:
        assert ctx.rehearsal is False
        assert session == run_session
        assert started_at <= finished_at
        return 1

    assert not Connections().viewer.notify_owner_on_pass
    enabled = replace(rig.app.context, notify_owner_on_pass=True)
    assert notify_owner_passes(enabled, show=show, platform="win32") == 0
    _finish_pass(rig, run)
    assert notify_owner_passes(rig.app.context, show=show, platform="win32") == 0
    assert notify_owner_passes(enabled, show=show, platform="linux") == 0
    assert notify_owner_passes(replace(enabled, rehearsal=True), show=show, platform="win32") == 0
    assert (
        notify_owner_passes(enabled, show=show, platform="win32", standalone_asks=standalone_asks)
        == 1
    )
    assert messages == [("Morning pass", "3 things need you")]
    assert notify_owner_passes(enabled, show=show, platform="win32") == 0


def test_os_handoff_failure_does_not_repeat_the_claim(
    rig: Rig, caplog: pytest.LogCaptureFixture
) -> None:
    run = _start_pass(rig)
    card = _ok(rig, "card", op="create", fields={"title": "Private card"})["card"]["handle"]
    _action(rig, card, "New private question", for_owner=True)
    _finish_pass(rig, run)
    enabled = replace(rig.app.context, notify_owner_on_pass=True)
    attempts: list[tuple[str, str]] = []

    def show(title: str, body: str) -> None:
        attempts.append((title, body))
        raise OSError("Sensitive failure detail")

    assert notify_owner_passes(enabled, show=show, platform="win32") == 0
    assert notify_owner_passes(enabled, show=show, platform="win32") == 0
    assert attempts == [("Morning pass", "1 thing needs you")]
    assert "showing the owner notification" in caplog.text
    assert "Sensitive failure detail" not in caplog.text
