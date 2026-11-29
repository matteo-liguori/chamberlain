"""A rehearsal keeps its Codex connection and completed report in the copy (S-21)."""

from contextlib import closing
from dataclasses import replace
from io import StringIO
from pathlib import Path
from types import SimpleNamespace

import pytest

from chamberlain.app.context import SourceRouter
from chamberlain.app.wiring import build_app
from chamberlain.attention import repo as attention_repo
from chamberlain.attention import sessions, tick
from chamberlain.connectors.fake import FakeProvider
from chamberlain.domain.events import EventKind
from chamberlain.domain.intents import MailSend
from chamberlain.ports.clock import ManualClock, SystemClock
from chamberlain.runs import plan, rehearsal
from chamberlain.runs.models import PassKind, RunState
from chamberlain.runs.schedule import REHEARSAL_AGENT, ScheduleSpec, apply_schedules
from chamberlain.surface import rehearsal as cli
from chamberlain.writes.core import Engine


def test_rehearsal_uses_its_own_scheduled_run_and_reports_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    now = SystemClock()
    with closing(build_app(tmp_path, clock=now)) as app:
        ctx = replace(app.context, rehearsal=True)
        spec = ScheduleSpec("afternoon", PassKind.MAIL, "00:00", "Europe/London")
        apply_schedules(ctx, [spec])
        _, run = rehearsal.prepare(ctx, "afternoon")
        apply_schedules(ctx, [spec])
        sessions.start(ctx.db, now, agent="inherited", purpose="scheduled", resume=None)
        assert tick.tick(ctx)
        assert rehearsal.latest(ctx) == run
        session = sessions.start(
            ctx.db, now, agent=REHEARSAL_AGENT, purpose="scheduled", resume=None
        )
        assert not tick.tick(replace(ctx, session=session.handle))
        work = attention_repo.candidates(ctx.db, session.handle, 10)
        assert EventKind.REPORT_DUE in {item.kind for item in work}
        running = rehearsal.latest(ctx)
        assert running is not None
        assert running.session == session.handle
        kept = app.call(
            "keep",
            {
                "session": session.handle,
                "kind": "artifact",
                "owner": running.report_owner or running.handle,
                "reason": "Rehearsal report",
                "text": "Synthetic afternoon report.",
            },
        )
        assert kept.ok, kept
        plan.plan_runs(ctx)
        completed = rehearsal.latest(ctx)
        assert completed is not None
        assert completed.state is RunState.FINISHED

        out = StringIO()
        monkeypatch.setattr(cli, "rehearsal_info", lambda _: SimpleNamespace(started_at=now.now()))
        monkeypatch.setattr(
            cli, "open_app", lambda _: SimpleNamespace(context=ctx, close=lambda: None)
        )
        monkeypatch.setattr(
            cli, "list_intents", lambda _: [{"summary": "Would have filed 2 emails"}]
        )
        cli.summary(tmp_path, out)
        assert "Would have filed 2 emails" in out.getvalue()
        assert "Synthetic afternoon report." in out.getvalue()


def test_codex_launcher_cannot_inherit_live_connections(tmp_path: Path) -> None:
    live = tmp_path / "live"
    copy = tmp_path / "data-rehearsal"
    command = cli._command("codex", copy, live, "gpt-6.2-sol", "medium")
    assert command[command.index("-C") + 1] == str(live)
    assert "--ephemeral" in command
    assert "--ignore-user-config" in command
    assert "shell_tool" in command
    assert "plugins" in command
    assert any(
        part.startswith("mcp_servers.chamberlain.args=")
        and str(copy).replace(chr(92), chr(92) * 2) in part
        for part in command
    )


def test_rehearsal_summary_names_the_draft_waiting_for_approval(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock = ManualClock()
    provider = FakeProvider(clock)
    source = "mail:test"
    provider.mail.add_source(source)
    with closing(
        build_app(tmp_path, clock=clock, sources=SourceRouter(mail={source: provider.mail}))
    ) as app:
        intent = MailSend(
            source=source, to=("owner@example.org",), subject="Approval example", body="Draft body"
        )
        Engine(app.context).propose_intent(intent, hold_for_owner=True)
        monkeypatch.setattr(
            cli, "rehearsal_info", lambda _: SimpleNamespace(started_at=clock.now())
        )
        monkeypatch.setattr(
            cli, "open_app", lambda _: SimpleNamespace(context=app.context, close=lambda: None)
        )
        out = StringIO()
        cli.summary(tmp_path, out)
        assert "Held for approval: Approval example" in out.getvalue()
        assert "Draft body" not in out.getvalue()


def test_operate_recognises_a_rehearsal_path_whatever_its_case(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    reset_paths: list[Path] = []
    monkeypatch.setattr(cli, "reset", reset_paths.append)
    copy = tmp_path / "Data-REHEARSAL"
    cli.operate(copy, "reset", StringIO(), selection=None, model="m", effort="e")
    assert reset_paths == [copy]
