"""One local-day report, with each pass accountable for its own update."""

from datetime import UTC, datetime
from typing import Any

from runs_rig import Rig

from chamberlain.app.wiring import run_tick
from chamberlain.attention.sessions import configured_zone
from chamberlain.domain.timefmt import ts
from chamberlain.runs import repo
from chamberlain.runs.models import PassKind, RunRow, RunState
from chamberlain.runs.reports import read_reports
from chamberlain.runs.schedule import ScheduleSpec, set_schedule


def begin_pass(rig: Rig, schedule: str, at: datetime) -> RunRow:
    rig.clock.set(at)
    run_tick(rig.app)
    due = repo.run_for_day(rig.ctx.db, schedule, at.date().isoformat())
    assert due is not None
    assert due.state == RunState.DUE
    rig.session = None
    zone = configured_zone(rig.ctx.data_root) or UTC
    started = rig.start(purpose="scheduled", scheduled_day=at.astimezone(zone).date().isoformat())
    assert started["ok"], started
    running = repo.get_run(rig.ctx.db, due.handle)
    assert running is not None
    assert running.state == RunState.RUNNING
    return running


def keep(rig: Rig, owner: str, text: str) -> dict[str, Any]:
    return rig.call("keep", kind="artifact", owner=owner, text=text, reason="Daily report")


def test_later_pass_and_chat_replace_one_report_until_next_days_first_pass(rig: Rig) -> None:
    set_schedule(rig.ctx, ScheduleSpec("morning", PassKind.MAIL, "08:00", "UTC"))
    set_schedule(rig.ctx, ScheduleSpec("afternoon", PassKind.MAIL, "14:00", "UTC"))
    set_schedule(rig.ctx, ScheduleSpec("evening", PassKind.MAIL, "19:00", "UTC"))

    first = begin_pass(rig, "morning", datetime(2026, 1, 5, 8, tzinfo=UTC))
    assert first.report_owner == first.handle
    assert repo.live_run(rig.ctx.db) == first
    morning = keep(rig, first.handle, "Morning text")
    assert morning["ok"], morning

    second = begin_pass(rig, "afternoon", datetime(2026, 1, 5, 14, tzinfo=UTC))
    assert second.report_owner == first.handle
    next_item = rig.call("next")
    assert next_item["ok"], next_item
    report_item = next(w for w in next_item["data"]["work"] if w["kind"] == "report.due")
    assert first.handle in report_item["summary"]
    assert repo.report_kept_at(rig.ctx.db, second.handle) is None
    refused = keep(rig, second.handle, "Incorrect owner")
    assert not refused["ok"]
    assert first.handle in refused["error"]["fix"]
    rig.clock.advance(minutes=2)
    afternoon = keep(rig, first.handle, "Afternoon text")
    assert afternoon["ok"], afternoon
    updated = repo.report_update(rig.ctx.db, first.handle)
    assert updated is not None
    assert updated.artifact == afternoon["data"]["handle"]
    assert updated.pass_run == second.handle
    assert updated.updated_at == ts(rig.clock.now())
    run_tick(rig.app)
    finished = repo.get_run(rig.ctx.db, second.handle)
    assert finished is not None
    assert finished.state == RunState.FINISHED
    assert [r.text for r in read_reports(rig.ctx, first.handle)] == ["Afternoon text"]

    third = begin_pass(rig, "evening", datetime(2026, 1, 5, 19, tzinfo=UTC))
    rig.session = None
    chat = rig.start()
    assert chat["ok"], chat
    assert chat["data"]["live_report"] == first.handle
    assert chat["data"]["live_report_text"] == updated.artifact
    changed = keep(rig, first.handle, "Chat text")
    assert changed["ok"], changed
    chat_update = repo.report_update(rig.ctx.db, first.handle)
    assert chat_update is not None
    assert chat_update.pass_run is None
    assert chat_update.session == chat["data"]["session"]
    rig.clock.advance(hours=4, minutes=1)
    run_tick(rig.app)
    evening = repo.get_run(rig.ctx.db, third.handle)
    assert evening is not None
    assert evening.state == RunState.INCOMPLETE
    assert evening.report_kept_at is None
    assert [r.text for r in read_reports(rig.ctx, first.handle)] == ["Chat text"]

    rig.clock.set(datetime(2026, 1, 6, 7, 59, tzinfo=UTC))
    before_next_pass = repo.live_run(rig.ctx.db)
    assert before_next_pass is not None
    assert before_next_pass.handle == first.handle
    tomorrow = begin_pass(rig, "morning", datetime(2026, 1, 6, 8, tzinfo=UTC))
    assert repo.live_run(rig.ctx.db) == tomorrow
    assert tomorrow.report_owner == tomorrow.handle
    frozen = repo.get_run(rig.ctx.db, first.handle)
    assert frozen is not None
    assert frozen.report_frozen_at == tomorrow.started_at
    refused = keep(rig, first.handle, "Old day changed")
    assert not refused["ok"]
    assert tomorrow.handle in refused["error"]["fix"]
    assert [r.text for r in read_reports(rig.ctx, first.handle)] == ["Chat text"]
    assert repo.report_update(rig.ctx.db, first.handle) == chat_update


def test_a_report_uses_the_profile_local_date_at_pass_start(rig: Rig) -> None:
    profile = rig.ctx.data_root / "config" / "connections.yaml"
    profile.parent.mkdir(parents=True, exist_ok=True)
    profile.write_text("timezone: Asia/Tokyo\n", encoding="utf-8")
    set_schedule(rig.ctx, ScheduleSpec("late", PassKind.MAIL, "20:00", "UTC"))

    run = begin_pass(rig, "late", datetime(2026, 1, 5, 20, tzinfo=UTC))
    assert run.day == "2026-01-05"
    assert run.report_day == "2026-01-06"
    assert run.report_zone == "Asia/Tokyo"
