"""The opt-in Desktop dispatcher over local storage and a synthetic queue."""

import json
import re
from collections.abc import Callable
from contextlib import closing
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from chamberlain.app.context import Context
from chamberlain.app.wiring import build_app, run_tick
from chamberlain.attention.repo import end_session, get_session
from chamberlain.domain.intents import IntentKind
from chamberlain.domain.operations import OperationState
from chamberlain.domain.timefmt import ts
from chamberlain.ports.clock import ManualClock
from chamberlain.review.homes import agent_homes
from chamberlain.runs import dispatch_repo, repo
from chamberlain.runs.models import PassKind, RunState
from chamberlain.runs.plan import plan_runs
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
        match = re.search(
            r'scheduled_day "([0-9-]+)" and scheduled_dispatch "([0-9a-f]{32})"', self.sent[-1]
        )
        assert match is not None
        return {"purpose": "scheduled", "scheduled_day": match[1], "scheduled_dispatch": match[2]}


class LocalDays(DayChats):
    def __init__(self, checkout: Path, adapter: LocalCodex) -> None:
        super().__init__(checkout, adapter)
        self.found = True
        self.create_fails = False
        self.created = 0
        self.lookups: list[tuple[date, ZoneInfo]] = []

    def resolve(self, ctx: Context, day: date, zone: ZoneInfo) -> Thread | None:
        assert ctx.dispatch_passes
        self.lookups.append((day, zone))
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

    def ensure(self, day: date, zone: ZoneInfo) -> Thread:
        if self.create_fails:
            raise ChamberlainError(ErrorCode.SOURCE_UNAVAILABLE, "Codex could not start the chat.")
        self.created += 1
        self.found = True
        return Thread(
            "new", self.checkout or Path(), Path(), datetime(2026, 1, 5, tzinfo=UTC), "", "", None
        )


def _afternoon_and_evening(tmp_path: Path, first_starts: tuple[int, int] | None):
    """A dispatching app with 14:00 and 19:00 passes; the 14:00 one starts at `first_starts` or
    is left waiting (None, the tick sleeping until 20:30)."""
    clock = ManualClock(datetime(2026, 1, 5, 6, 0, tzinfo=UTC))
    codex = LocalCodex()
    days = LocalDays(tmp_path, codex)
    app = build_app(tmp_path, clock=clock, dispatch_passes=True)
    ctx = app.context
    set_schedule(ctx, ScheduleSpec("afternoon", PassKind.MAIL, "14:00", "UTC"))
    set_schedule(ctx, ScheduleSpec("evening", PassKind.MAIL, "19:00", "UTC"))
    if first_starts is None:
        clock.advance(hours=14, minutes=30)  # 20:30: both passes are waiting
    else:
        clock.advance(hours=first_starts[0] - 6, minutes=first_starts[1])
        run_tick(app)
        dispatch.tick(ctx, days)
        run = repo.run_for_day(ctx.db, "afternoon", DAY)
        assert run is not None
        assert app.call("start", codex.start_request()).ok
        run = repo.run_for_day(ctx.db, "afternoon", DAY)
        assert run is not None
        assert run.session is not None
        done = {"kind": "artifact", "owner": run.handle, "reason": "r", "text": "Done."}
        assert app.call("keep", {**done, "session": run.session}).ok
        clock.advance(hours=19 - first_starts[0], minutes=-first_starts[1])  # 19:00
    run_tick(app)
    dispatch.tick(ctx, days)
    return app, codex


@pytest.mark.parametrize(("started", "evening_sent"), [((18, 50), False), ((16, 0), True)])
def test_a_pass_is_folded_in_when_another_started_within_two_hours_of_it(
    tmp_path: Path, started: tuple[int, int], evening_sent: bool
) -> None:
    app, codex = _afternoon_and_evening(tmp_path, started)
    with closing(app):
        evening = repo.run_for_day(app.context.db, "evening", DAY)
        assert evening is not None
        assert len(codex.sent) == (2 if evening_sent else 1)
        assert (evening.state is not RunState.MISSED) == evening_sent


def test_of_two_waiting_passes_only_the_newest_is_dispatched(tmp_path: Path) -> None:
    app, codex = _afternoon_and_evening(tmp_path, None)
    with closing(app):
        assert len(codex.sent) == 1
        assert "evening pass" in codex.sent[0]
        older = repo.run_for_day(app.context.db, "afternoon", DAY)
        assert older is not None
        assert older.state is RunState.MISSED


@pytest.mark.parametrize("outcome", ["retryable", "write_recorded", "report_kept"])
def test_native_end_only_settles_its_own_started_dispatch(tmp_path: Path, outcome: str) -> None:
    clock = ManualClock(datetime(2026, 1, 5, 8, 58, tzinfo=UTC))
    codex = LocalCodex()
    days = LocalDays(tmp_path, codex)
    spec = ScheduleSpec("morning", PassKind.MAIL, "09:00", "UTC")

    def row(kind: str, **payload: object) -> str:
        return json.dumps({"type": kind, "payload": payload}) + "\n"

    with closing(build_app(tmp_path, clock=clock, dispatch_passes=True)) as app:
        ctx = app.context
        set_schedule(ctx, spec)
        clock.advance(minutes=2)
        run_tick(app)
        dispatched = dispatch.tick(ctx, days)
        assert dispatched is not None
        assert dispatched["state"] == "queued"
        request = codex.start_request()
        assert app.call("start", request).ok
        run = repo.run_for_day(ctx.db, spec.name, DAY)
        assert run is not None
        assert run.session is not None
        attempt = dispatch_repo.find(ctx.db, request["scheduled_dispatch"])
        assert attempt is not None
        session = run.session
        directory = agent_homes().codex_transcripts
        directory.mkdir(parents=True)
        path = directory / f"rollout-{DAY}-{attempt.thread}.jsonl"

        def header(source: str) -> str:
            return row(
                "session_meta",
                id=attempt.thread,
                cwd=str(tmp_path),
                timestamp=stamp(clock),
                source=source,
                originator="Codex Desktop",
            )

        def started(result_session: str) -> str:
            return row(
                "event_msg",
                type="item_completed",
                thread_id=attempt.thread,
                turn_id="scheduled-turn",
                item={
                    "type": "McpToolCall",
                    "server": "chamberlain",
                    "tool": "start",
                    "arguments": request,
                    "result": {
                        "isError": False,
                        "structuredContent": {"ok": True, "data": {"session": result_session}},
                    },
                    "status": "completed",
                },
            )

        terminal = row("event_msg", type="task_complete", turn_id="scheduled-turn")
        if outcome == "retryable":
            for non_proof in (
                header("exec") + started(session) + terminal,
                header("vscode") + started("different-session") + terminal,
                header("vscode") + started(session) + terminal.rstrip("\n"),
                header("vscode")
                + started(session)
                + row("event_msg", type="task_complete", turn_id="owner-chat-turn"),
            ):
                path.write_text(non_proof, encoding="utf-8")
                run_tick(app)
                assert repo.runs_in_states(ctx.db, (RunState.RUNNING.value,)) == [run]

        if outcome == "report_kept":
            assert app.call(
                "keep",
                {
                    "kind": "artifact",
                    "owner": run.handle,
                    "reason": "Pass",
                    "text": "Done.",
                    "session": session,
                },
            ).ok
        if outcome == "write_recorded":
            terminal = row("event_msg", type="turn_aborted", turn_id="scheduled-turn")
            writes_repo.insert_operation(
                ctx.db,
                handle="op_leased",
                idempotency_key="leased",
                kind=IntentKind.MAIL_SEND,
                source_id="mail:test",
                card=None,
                session=session,
                intent_sha256="0" * 64,
                intent_json="{}",
                refs_json="[]",
                at=stamp(clock),
            )
            assert writes_repo.update_operation(
                ctx.db,
                "op_leased",
                expected_state=OperationState.PROPOSED,
                state=OperationState.DISPATCHED.value,
                lease_owner="worker",
                lease_expires_at=ts(clock.now() + timedelta(seconds=30)),
            )

        path.write_text(header("vscode") + started(session) + terminal, encoding="utf-8")
        run_tick(app)
        if outcome == "write_recorded":
            assert repo.runs_in_states(ctx.db, (RunState.RUNNING.value,)) == [run]
            clock.advance(seconds=31)
            run_tick(app)
            op = writes_repo.get_operation(ctx.db, "op_leased")
            assert op is not None
            assert op.state == OperationState.UNCERTAIN

        settled = repo.get_run(ctx.db, run.handle)
        current_session = get_session(ctx.db, session)
        assert settled is not None
        assert current_session is not None
        if outcome == "report_kept":
            assert settled.state is RunState.FINISHED
            assert current_session.ended_at is None
        else:
            assert settled.state is RunState.INCOMPLETE
            assert current_session.ended_at == stamp(clock)
            assert schedule_api.retry_state(ctx, settled) == (outcome == "retryable")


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
        days.create_fails = True
        result = dispatch.tick(ctx, days)
        assert result is not None
        assert result["state"] == ErrorCode.SOURCE_UNAVAILABLE.value
        assert dispatch_repo.pending(ctx.db) is None
        assert not codex.sent
        assert schedule_api.state(ctx)["problem"]["code"] == ErrorCode.SOURCE_UNAVAILABLE.value
        chat = ChatAPI(DayChats(None, codex)).read(ctx, None, None)
        assert chat["dispatch_problem"]["message"] == result["message"]
        days.create_fails = False  # the tick now creates the missing day chat itself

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
        assert days.created == 1
        assert len(codex.sent) == 1
        assert app.call("start", codex.start_request()).ok
        assert not app.call("start", codex.start_request()).ok
        after = repo.get_run(ctx.db, before.handle)
        assert after is not None
        assert after.state is RunState.RUNNING
        assert dispatch.tick(ctx, days) is not None
        assert schedule_api.state(ctx)["problem"] is None
        assert len(codex.sent) == 1


def test_cross_zone_dispatch_uses_schedule_day_for_session_and_profile_day_for_chat_and_report(
    tmp_path: Path,
) -> None:
    clock = ManualClock(datetime(2026, 1, 5, 23, 29, tzinfo=UTC))
    codex = LocalCodex()
    days = LocalDays(tmp_path, codex)
    config = tmp_path / "config"
    config.mkdir()
    (config / "connections.yaml").write_text(
        "version: 1\ntimezone: Europe/London\n", encoding="utf-8"
    )
    with closing(build_app(tmp_path, clock=clock, dispatch_passes=True)) as app:
        ctx = app.context
        spec = ScheduleSpec("morning", PassKind.MAIL, "08:30", "Asia/Tokyo")
        schedule = set_schedule(ctx, spec)
        clock.advance(minutes=1)
        run_tick(app)
        assert schedule_api.schedule_state(ctx, schedule, busy=False)["run_now"]
        result = dispatch.tick(ctx, days)
        assert result is not None
        assert result["state"] == "queued"
        assert days.lookups == [(date(2026, 1, 5), ZoneInfo("Europe/London"))]
        request = codex.start_request()
        assert request["scheduled_day"] == "2026-01-06"
        rejected = app.call("start", {**request, "scheduled_day": "2026-01-05"})
        assert rejected.error is not None
        assert rejected.error.code == ErrorCode.OPERATION_ALREADY_SETTLED
        assert app.call("start", request).ok
        run = repo.run_for_day(ctx.db, spec.name, "2026-01-06")
        assert run is not None
        assert run.session is not None
        assert run.report_day == "2026-01-05"
        assert run.report_zone == "Europe/London"

        clock.advance(minutes=30)  # midnight in London, still the same day in Tokyo
        assert app.call("next", {"session": run.session}).ok
        assert app.call(
            "start", {"purpose": "scheduled", "resume": run.session, "scheduled_day": run.day}
        ).ok
        assert app.call(
            "keep",
            {
                "kind": "artifact",
                "owner": run.handle,
                "reason": "Pass report",
                "text": "The pass completed.",
                "session": run.session,
            },
        ).ok
        run_tick(app)
        finished = repo.get_run(ctx.db, run.handle)
        assert finished is not None
        assert finished.state is RunState.FINISHED
        assert repo.report_handles(ctx.db, run.handle)

        clock.advance(hours=15)  # midnight in Tokyo
        stale = app.call("next", {"session": run.session})
        assert stale.error is not None
        assert stale.error.code == ErrorCode.SESSION_STALE


def test_cross_zone_dispatch_token_expires_at_schedule_midnight(tmp_path: Path) -> None:
    clock = ManualClock(datetime(2026, 1, 6, 4, 29, tzinfo=UTC))
    codex = LocalCodex()
    days = LocalDays(tmp_path, codex)
    with closing(build_app(tmp_path, clock=clock, dispatch_passes=True)) as app:
        ctx = app.context
        spec = ScheduleSpec("night", PassKind.MAIL, "23:30", "America/New_York")
        set_schedule(ctx, spec)
        clock.advance(minutes=1)
        run_tick(app)
        result = dispatch.tick(ctx, days)
        assert result is not None
        assert result["state"] == "queued"
        request = codex.start_request()
        assert request["scheduled_day"] == "2026-01-05"

        clock.advance(minutes=30)  # midnight in New York, still within six hours
        rejected = app.call("start", request)
        assert rejected.error is not None
        assert rejected.error.code == ErrorCode.OPERATION_ALREADY_SETTLED
        run_tick(app)
        assert dispatch.tick(ctx, days) is None
        assert len(codex.sent) == 1
        run = repo.run_for_day(ctx.db, spec.name, "2026-01-05")
        assert run is not None
        assert run.state is RunState.MISSED
        assert run.session is None


def test_pause_manual_start_and_safe_retry(tmp_path: Path) -> None:
    clock = ManualClock(datetime(2026, 1, 5, 8, 58, tzinfo=UTC))
    codex = LocalCodex()
    days = LocalDays(tmp_path, codex)
    passes = schedule_api.ManualPasses(days, spawn=lambda work: work())
    spec = ScheduleSpec("morning", PassKind.MAIL, "09:00", "UTC")
    with closing(build_app(tmp_path, clock=clock, dispatch_passes=True)) as app:
        ctx = app.context
        set_schedule(ctx, spec)
        schedule_api.control(ctx, {"action": "pause", "schedule": spec.name}, passes)
        assert set_schedule(ctx, spec).paused
        clock.advance(minutes=2)
        run_tick(app)
        assert dispatch.tick(ctx, days) is None
        assert repo.run_for_day(ctx.db, spec.name, DAY) is None
        schedule_api.control(ctx, {"action": "run_now", "schedule": spec.name}, passes)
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
        schedule_api.control(ctx, {"action": "retry", "run": first.handle}, passes)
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
            schedule_api.control(ctx, {"action": "retry", "run": first.handle}, passes)
        assert len(codex.sent) == 2


def test_paused_days_do_not_become_missed_history_on_resume(tmp_path: Path) -> None:
    clock = ManualClock(datetime(2026, 1, 5, 8, 58, tzinfo=UTC))
    days = LocalDays(tmp_path, LocalCodex())
    passes = schedule_api.ManualPasses(days, spawn=lambda work: work())
    spec = ScheduleSpec("morning", PassKind.MAIL, "09:00", "UTC")
    with closing(build_app(tmp_path, clock=clock, dispatch_passes=True)) as app:
        ctx = app.context
        set_schedule(ctx, spec)
        plan_runs(ctx)
        schedule_api.control(ctx, {"action": "pause", "schedule": spec.name}, passes)
        clock.advance(hours=48)
        schedule_api.control(ctx, {"action": "resume", "schedule": spec.name}, passes)
        plan_runs(ctx)
        assert repo.recent_runs(ctx.db, 10) == []
        clock.advance(hours=24)
        plan_runs(ctx)
        assert [(run.day, run.state) for run in repo.recent_runs(ctx.db, 10)] == [
            ("2026-01-07", RunState.MISSED)
        ]


def test_manual_run_now_queues_in_a_worker_and_the_serving_thread_confirms_it(
    tmp_path: Path,
) -> None:
    clock = ManualClock(datetime(2026, 1, 5, 9, 2, tzinfo=UTC))
    codex = LocalCodex()
    days = LocalDays(tmp_path, codex)
    captured: list[Callable[[], None]] = []
    passes = schedule_api.ManualPasses(days, spawn=captured.append)
    with closing(build_app(tmp_path, clock=clock, dispatch_passes=True)) as app:
        ctx = app.context
        set_schedule(ctx, ScheduleSpec("morning", PassKind.MAIL, "09:00", "UTC"))
        run_tick(app)
        body = {"action": "run_now", "schedule": "morning"}
        assert schedule_api.control(ctx, body, passes)["pending"] is True
        assert not codex.sent  # the serving thread never reached Codex
        claim = dispatch_repo.pending(ctx.db)
        assert claim is not None
        assert claim.state == "uncertain"
        shown = schedule_api.state(ctx, days, passes)
        assert shown["busy"] == schedule_api.STARTING
        assert shown["starting"]
        with pytest.raises(ChamberlainError, match="may already be queued"):
            schedule_api.control(ctx, body, passes)
        captured.pop()()  # the worker finishes; only the next read touches the database
        assert len(codex.sent) == 1
        assert dispatch_repo.pending(ctx.db) == claim
        shown = schedule_api.state(ctx, days, passes)
        assert not shown["starting"]
        assert shown["outcome"] is None
        confirmed = dispatch_repo.pending(ctx.db)
        assert confirmed is not None
        assert confirmed.state == "queued"


def test_manual_start_without_desktop_releases_the_claim_and_says_why(tmp_path: Path) -> None:
    clock = ManualClock(datetime(2026, 1, 5, 9, 2, tzinfo=UTC))
    codex = LocalCodex()
    days = LocalDays(tmp_path, codex)
    passes = schedule_api.ManualPasses(days, spawn=lambda work: work())
    with closing(build_app(tmp_path, clock=clock, dispatch_passes=True)) as app:
        ctx = app.context
        set_schedule(ctx, ScheduleSpec("morning", PassKind.MAIL, "09:00", "UTC"))
        run_tick(app)
        body = {"action": "run_now", "schedule": "morning"}
        codex.ensure_app = lambda: False  # type: ignore[method-assign]
        assert schedule_api.control(ctx, body, passes)["pending"] is True
        shown = schedule_api.state(ctx, days, passes)
        assert shown["outcome"]["message"].startswith("Manual passes require Codex Desktop")
        assert not shown["starting"]
        assert dispatch_repo.pending(ctx.db) is None
        assert not codex.sent
        codex.ensure_app = lambda: True  # type: ignore[method-assign]
        assert schedule_api.control(ctx, body, passes)["pending"] is True
        assert len(codex.sent) == 1
        assert schedule_api.state(ctx, days, passes)["outcome"] is None
