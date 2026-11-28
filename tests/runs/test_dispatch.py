"""The opt-in Desktop dispatcher over local storage and a synthetic queue."""

import re
from collections.abc import Callable
from contextlib import closing
from datetime import UTC, date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from chamberlain.app.context import Context
from chamberlain.app.wiring import build_app, run_tick
from chamberlain.attention.repo import end_session
from chamberlain.domain.intents import IntentKind
from chamberlain.ports.clock import ManualClock
from chamberlain.runs import dispatch_repo, repo
from chamberlain.runs.models import PassKind, RunState
from chamberlain.runs.schedule import ScheduleSpec, set_schedule
from chamberlain.schema.errors import ChamberlainError, ErrorCode
from chamberlain.store.migrate import stamp
from chamberlain.surface.agent import dispatch
from chamberlain.surface.agent.codex import CodexAdapter, Thread
from chamberlain.surface.agent.days import DayChats
from chamberlain.surface.viewer import schedule_api
from chamberlain.surface.viewer.chat_api import ChatAPI
from chamberlain.writes import repo as writes_repo

DAY = "2026-01-05"


class LocalCodex(CodexAdapter):
    def __init__(self) -> None:
        self.sent: list[str] = []
        self.before_return: Callable[[], None] | None = None

    def ensure_app(self) -> bool:
        return True

    def queue(self, thread_id: str, text: str) -> None:
        self.sent.append(text)
        if self.before_return is not None:
            self.before_return()

    def start_request(self) -> dict[str, str]:
        match = re.search(r'scheduled_dispatch "([0-9a-f]{32})"', self.sent[-1])
        assert match is not None
        return {"purpose": "scheduled", "scheduled_day": DAY, "scheduled_dispatch": match[1]}


class LocalDays(DayChats):
    def __init__(self, checkout: Path, adapter: LocalCodex) -> None:
        super().__init__(checkout, adapter)
        self.found = True

    def resolve(
        self, ctx: Context, day: date, zone: ZoneInfo, *, allow_manual: bool = False
    ) -> Thread | None:
        assert allow_manual
        if not self.found:
            return None
        return Thread(
            "1b7a82c0-cbf9-415d-8421-c411b1f45100",
            ctx.data_root,
            ctx.data_root / "rollout.jsonl",
            ctx.clock.now(),
            "vscode",
            "Codex Desktop",
            None,
        )


def test_reservation_blocks_a_second_delivery_and_exactly_one_start(tmp_path: Path) -> None:
    clock = ManualClock(datetime(2026, 1, 5, 8, 58, tzinfo=UTC))
    codex = LocalCodex()
    days = LocalDays(tmp_path, codex)
    with closing(build_app(tmp_path, clock=clock, dispatch_passes=True)) as app:
        ctx = app.context
        set_schedule(ctx, ScheduleSpec("morning", PassKind.MAIL, "09:00", "UTC"))
        clock.advance(minutes=3)
        run_tick(app)
        rejected = app.call("start", {"purpose": "scheduled", "scheduled_day": DAY})
        assert not rejected.ok
        before = repo.run_for_day(ctx.db, "morning", DAY)
        assert before is not None
        assert before.state is RunState.DUE
        days.found = False
        result = dispatch.tick(ctx, days)
        assert result is not None
        assert result["state"] == ErrorCode.SOURCE_UNAVAILABLE.value
        assert dispatch_repo.pending(ctx.db) is None
        assert not codex.sent
        assert schedule_api.state(ctx)["problem"]["code"] == ErrorCode.SOURCE_UNAVAILABLE.value
        chat = ChatAPI(DayChats(None, codex)).read(ctx, None, None)
        assert chat["dispatch_problem"]["message"] == result["message"]
        days.found = True

        def simulate_timeout() -> None:
            result = dispatch.tick(ctx, days)
            assert result is not None
            assert result["state"] == ErrorCode.OPERATION_UNCERTAIN.value
            raise ChamberlainError(ErrorCode.OPERATION_UNCERTAIN, "Queue outcome unknown.")

        codex.before_return = simulate_timeout
        result = dispatch.tick(ctx, days)
        assert result is not None
        assert result["state"] == ErrorCode.OPERATION_UNCERTAIN.value
        assert dispatch.tick(ctx, days) == {
            "state": ErrorCode.OPERATION_UNCERTAIN.value,
            "message": "A pass may already be queued. Check the Codex day chat before continuing.",
        }
        assert len(codex.sent) == 1
        assert "ran late" in codex.sent[0]
        assert app.call("start", codex.start_request()).ok
        assert not app.call("start", codex.start_request()).ok
        after = repo.get_run(ctx.db, before.handle)
        assert after is not None
        assert after.state is RunState.RUNNING
        assert dispatch.tick(ctx, days) is not None
        assert schedule_api.state(ctx)["problem"] is None
        assert len(codex.sent) == 1


def test_pause_manual_start_and_safe_retry(tmp_path: Path) -> None:
    clock = ManualClock(datetime(2026, 1, 5, 8, 58, tzinfo=UTC))
    codex = LocalCodex()
    days = LocalDays(tmp_path, codex)
    spec = ScheduleSpec("morning", PassKind.MAIL, "09:00", "UTC")
    with closing(build_app(tmp_path, clock=clock, dispatch_passes=True)) as app:
        ctx = app.context
        set_schedule(ctx, spec)
        schedule_api.control(ctx, {"action": "pause", "schedule": spec.name}, days)
        assert set_schedule(ctx, spec).paused
        clock.advance(minutes=2)
        run_tick(app)
        assert dispatch.tick(ctx, days) is None
        assert repo.run_for_day(ctx.db, spec.name, DAY) is None
        schedule_api.control(ctx, {"action": "run_now", "schedule": spec.name}, days)
        first_start = codex.start_request()
        assert app.call("start", first_start).ok
        first = repo.run_for_day(ctx.db, spec.name, DAY)
        assert first is not None
        assert first.session is not None
        clock.advance(minutes=2)
        end_session(ctx.db, first.session, stamp(clock))
        run_tick(app)
        ended = app.call("next", {"session": first.session})
        assert not ended.ok
        failed = repo.get_run(ctx.db, first.handle)
        assert failed is not None
        assert failed.state is RunState.INCOMPLETE
        assert schedule_api.retry_state(ctx, failed)
        schedule_api.control(ctx, {"action": "retry", "run": first.handle}, days)
        assert not app.call("start", first_start).ok
        second_start = codex.start_request()
        assert app.call("start", second_start).ok
        second = repo.get_run(ctx.db, first.handle)
        assert second is not None
        assert second.session
        assert second.session != first.session
        assert second.started_at != first.started_at
        assert second.finished_at is None
        assert second.report_owner == first.report_owner
        attempt = dispatch_repo.find(ctx.db, second_start["scheduled_dispatch"])
        assert attempt is not None
        assert attempt.previous_session == first.session
        assert attempt.previous_started_at == first.started_at
        assert attempt.previous_finished_at == failed.finished_at

        now = stamp(clock)
        writes_repo.insert_operation(
            ctx.db,
            handle="op_test",
            idempotency_key="test",
            kind=IntentKind.MAIL_SEND,
            source_id="mail:test",
            card=None,
            session=second.session,
            intent_sha256="0" * 64,
            intent_json="{}",
            refs_json="[]",
            at=now,
        )
        end_session(ctx.db, second.session, now)
        run_tick(app)
        with pytest.raises(ChamberlainError, match="cannot be repeated safely"):
            schedule_api.control(ctx, {"action": "retry", "run": first.handle}, days)
        assert len(codex.sent) == 2
