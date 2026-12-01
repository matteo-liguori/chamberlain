"""Runs: the schedule record, due passes, the wrong-day stop and run-owned reports.

Rules: docs/contracts/07-attention.md (`schedule.pass_due`, A-2, R10) and
docs/contracts/06-memory.md (M-4, M-10, lifetime table).
"""

from dataclasses import replace
from datetime import UTC, datetime
from typing import Any

import pytest
from runs_rig import Rig

from chamberlain.app.wiring import COMPACTORS, run_tick
from chamberlain.memory.artifacts import blob_path
from chamberlain.memory.sweeper import sweep
from chamberlain.runs import repo
from chamberlain.runs.maintenance import trim_runs
from chamberlain.runs.models import PassKind, RunState
from chamberlain.runs.plan import INCOMPLETE_REPORT, due_passes, plan_runs
from chamberlain.runs.reports import read_reports, store_report
from chamberlain.runs.schedule import ScheduleSpec, apply_schedules, list_schedules, set_schedule
from chamberlain.schema.errors import ChamberlainError

MORNING = ScheduleSpec(
    name="morning-mail",
    kind=PassKind.MAIL,
    at_local="08:00",
    zone="UTC",
    weekdays=frozenset({1, 2, 3, 4, 5}),
)


def states(rig: Rig) -> list[str]:
    return [run.state.value for run in repo.recent_runs(rig.ctx.db, 10)]


def pass_events(rig: Rig) -> list[Any]:
    return rig.rows(
        "SELECT * FROM events WHERE kind = 'schedule.pass_due' AND state IN ('new', 'delivered')"
    )


def due_at_eight(rig: Rig) -> None:
    set_schedule(rig.ctx, MORNING)
    rig.clock.advance(hours=2)  # 08:00 UTC on Monday 2026-01-05
    run_tick(rig.app)


def test_the_schedule_record_is_validated_and_replaced_as_a_whole(rig: Rig) -> None:
    for bad in (
        ScheduleSpec("Bad Name", PassKind.MAIL, "08:00", "UTC"),
        ScheduleSpec("a", PassKind.MAIL, "8:00", "UTC"),
        ScheduleSpec("a", PassKind.MAIL, "25:00", "UTC"),
        ScheduleSpec("a", PassKind.MAIL, "08:00", "Not/AZone"),
        ScheduleSpec("a", PassKind.MAIL, "08:00", "UTC", weekdays=frozenset({0})),
    ):
        with pytest.raises(ChamberlainError) as raised:
            set_schedule(rig.ctx, bad)
        assert raised.value.code.value == "config.invalid"
    assert list_schedules(rig.ctx) == []
    other = ScheduleSpec("calendar-check", PassKind.CALENDAR, "07:30", "Europe/London")
    apply_schedules(rig.ctx, [MORNING, other])
    assert [row.name for row in list_schedules(rig.ctx)] == ["calendar-check", "morning-mail"]
    apply_schedules(rig.ctx, [other])
    assert [row.name for row in list_schedules(rig.ctx)] == ["calendar-check"]
    with pytest.raises(ChamberlainError):
        apply_schedules(rig.ctx, [other, ScheduleSpec("zzz", PassKind.MAIL, "99:99", "UTC")])
    assert [row.name for row in list_schedules(rig.ctx)] == ["calendar-check"]


def test_a_pass_is_due_from_its_time_on_its_weekdays_once_a_day(rig: Rig) -> None:
    set_schedule(rig.ctx, MORNING)
    run_tick(rig.app)
    assert states(rig) == []  # 06:00, not yet
    rig.clock.advance(hours=2)
    run_tick(rig.app)
    run_tick(rig.app)
    assert states(rig) == ["due"]
    assert len(pass_events(rig)) == 1
    assert [p["kind"] for p in due_passes(rig.ctx)] == ["mail"]
    rig.clock.advance(hours=5 * 24)  # Saturday 2026-01-10: no run on a weekend
    apply_schedules(rig.ctx, [MORNING])  # normal startup reapplies unchanged configuration
    run_tick(rig.app)
    expected = [(f"2026-01-0{day}", RunState.MISSED) for day in range(9, 4, -1)]
    runs = repo.recent_runs(rig.ctx.db, 10)
    assert [(run.day, run.state) for run in runs] == expected
    assert pass_events(rig) == []
    assert due_passes(rig.ctx) == []
    run_tick(rig.app)
    assert repo.recent_runs(rig.ctx.db, 10) == runs


def test_an_offline_pass_crossing_its_local_midnight_is_history_even_within_six_hours(
    rig: Rig,
) -> None:
    evening = ScheduleSpec("evening", PassKind.MAIL, "23:30", "Asia/Tokyo")
    rig.clock.set(datetime(2026, 1, 5, 14, 0, tzinfo=UTC))  # Monday 23:00 in Tokyo
    set_schedule(rig.ctx, evening)
    run_tick(rig.app)
    assert states(rig) == []
    rig.clock.advance(hours=1)  # Tokyo is now Tuesday, while UTC is still Monday
    run_tick(rig.app)
    run = repo.run_for_day(rig.ctx.db, evening.name, "2026-01-05")
    assert run is not None
    assert run.state is RunState.MISSED
    assert run.due_at == "2026-01-05T14:30:00Z"
    assert run.finished_at == "2026-01-05T15:00:00Z"
    assert due_passes(rig.ctx) == []
    assert pass_events(rig) == []


def test_first_planner_observation_establishes_the_history_boundary(rig: Rig) -> None:
    set_schedule(rig.ctx, MORNING)
    rig.clock.advance(hours=24)  # Monday's pass falls before the first observation.
    plan_runs(rig.ctx)
    assert states(rig) == []
    rig.clock.advance(hours=24)
    plan_runs(rig.ctx)
    assert [(run.day, run.state) for run in repo.recent_runs(rig.ctx.db, 10)] == [
        ("2026-01-06", RunState.MISSED)
    ]


@pytest.mark.parametrize("disabled", [False, True], ids=["reschedule", "reenable"])
def test_revised_schedule_does_not_infer_history_from_its_previous_configuration(
    rig: Rig, disabled: bool
) -> None:
    set_schedule(rig.ctx, MORNING)
    plan_runs(rig.ctx)
    if disabled:
        set_schedule(rig.ctx, replace(MORNING, enabled=False))
    rig.clock.advance(hours=48)
    set_schedule(rig.ctx, MORNING if disabled else replace(MORNING, at_local="09:00"))
    plan_runs(rig.ctx)
    assert states(rig) == []
    rig.clock.advance(hours=24)
    plan_runs(rig.ctx)
    assert [(run.day, run.state) for run in repo.recent_runs(rig.ctx.db, 10)] == [
        ("2026-01-07", RunState.MISSED)
    ]


def test_backfill_stops_at_the_existing_run_retention_boundary(rig: Rig) -> None:
    set_schedule(rig.ctx, replace(MORNING, weekdays=frozenset(range(1, 8))))
    plan_runs(rig.ctx)
    rig.clock.advance(hours=60 * 24)
    plan_runs(rig.ctx)
    runs = repo.recent_runs(rig.ctx.db, 100)
    assert len(runs) == 35
    assert runs[-1].day == "2026-01-30"
    assert runs[0].day == "2026-03-05"
    assert all(run.state is RunState.MISSED for run in runs)
    assert trim_runs(rig.ctx, rig.clock.now()) == 0


@pytest.mark.parametrize(
    ("seconds_late", "expected"), [(6 * 3600, "due"), (6 * 3600 + 1, "missed")]
)
def test_a_pass_can_start_through_six_hours_late_on_its_own_day(
    rig: Rig, seconds_late: int, expected: str
) -> None:
    set_schedule(rig.ctx, MORNING)
    rig.clock.advance(hours=2, seconds=seconds_late)
    run_tick(rig.app)
    assert states(rig) == [expected]
    assert bool(pass_events(rig)) == bool(due_passes(rig.ctx)) == (expected == "due")


def test_the_due_pass_reaches_the_scheduled_start_as_a_work_item(rig: Rig) -> None:
    due_at_eight(rig)
    run = repo.recent_runs(rig.ctx.db, 1)[0]
    started = rig.start(purpose="scheduled", scheduled_day=run.day)
    assert started["ok"], started
    item = next(w for w in started["data"]["work"] if w["kind"] == "schedule.pass_due")
    assert item["subject"] == run.handle
    assert run.handle in item["summary"]
    assert rig.call("next")["ok"]  # the next tick sees the scheduled session
    assert repo.get_run(rig.ctx.db, run.handle).state is RunState.RUNNING  # type: ignore[union-attr]


def test_a_scheduled_pass_produces_one_report_owned_by_and_1_related_checks(rig: Rig) -> None:
    # a_scheduled_pass_produces_one_report_owned_by_its_run
    due_at_eight(rig)
    run = repo.recent_runs(rig.ctx.db, 1)[0]
    rig.start(purpose="scheduled", scheduled_day=run.day)
    kept = rig.call(
        "keep", kind="artifact", owner=run.handle, reason="Morning mail report", text="3 new."
    )
    assert kept["ok"], kept
    rig.clock.advance(minutes=2)
    run_tick(rig.app)
    done = repo.get_run(rig.ctx.db, run.handle)
    assert done is not None
    assert done.state is RunState.FINISHED
    reports = read_reports(rig.ctx, run.handle)
    assert [r.text for r in reports] == ["3 new."]
    assert [
        r["owner_kind"]
        for r in rig.rows(
            "SELECT o.owner_kind FROM artifact_owners o JOIN artifacts a ON a.handle = o.artifact "
            "WHERE a.filename IS NOT 'report-outline.txt'"
        )
    ] == ["run"]
    assert pass_events(rig) == []  # the condition ended, so the event expired (A-2)
    assert store_report(rig.ctx, run.handle, "ignored") == reports[0].handle  # one report only
    sha = rig.rows("SELECT sha256 FROM artifacts WHERE handle = ?", reports[0].handle)[0]["sha256"]
    assert blob_path(rig.ctx.data_root, sha).exists()
    rig.clock.advance(hours=31 * 24)  # past the 30-day default, before the run row goes (35 days)
    sweep(rig.ctx, rig.clock.now(), compactors=COMPACTORS)
    sweep(rig.ctx, rig.clock.now(), compactors=COMPACTORS)
    assert repo.get_run(rig.ctx.db, run.handle) is not None  # the report expired on its own
    assert read_reports(rig.ctx, run.handle) == []
    assert not blob_path(rig.ctx.data_root, sha).exists()

    # a_run_owned_report_survives_sweeps_until_its_lifetime_then_the_sweeper_removes_it
    due_at_eight(rig)
    run = repo.recent_runs(rig.ctx.db, 1)[0]
    handle = store_report(rig.ctx, run.handle, "Harness-written report.")
    assert handle is not None
    sha = rig.rows("SELECT sha256 FROM artifacts WHERE handle = ?", handle)[0]["sha256"]
    rig.clock.advance(hours=120)
    sweep(rig.ctx, rig.clock.now(), compactors=COMPACTORS)
    assert [r.text for r in read_reports(rig.ctx, run.handle)] == ["Harness-written report."]
    rig.clock.advance(hours=240)  # past the 14-day lifetime the harness gives its reports
    sweep(rig.ctx, rig.clock.now(), compactors=COMPACTORS)
    assert read_reports(rig.ctx, run.handle) == []
    assert rig.rows("SELECT state FROM artifacts WHERE handle = ?", handle)[0]["state"] in (
        "released",
        "deleted",
    )
    sweep(rig.ctx, rig.clock.now(), compactors=COMPACTORS)
    assert not blob_path(rig.ctx.data_root, sha).exists()


def test_r10_the_hold_of_a_run_ends_with_the_run_row_and_1_related_checks(rig: Rig) -> None:
    # the_hold_of_a_run_ends_with_the_run_row
    due_at_eight(rig)
    run = repo.recent_runs(rig.ctx.db, 1)[0]
    store_report(rig.ctx, run.handle, "Report.")
    rig.clock.advance(hours=864)  # the run row goes 35 days after its day
    sweep(rig.ctx, rig.clock.now(), compactors=COMPACTORS)
    assert repo.get_run(rig.ctx.db, run.handle) is None
    sweep(rig.ctx, rig.clock.now(), compactors=COMPACTORS)
    assert rig.rows("SELECT * FROM artifact_owners") == []

    # r10_a_scheduled_start_for_an_earlier_day_must_stop
    due_at_eight(rig)
    run = repo.recent_runs(rig.ctx.db, 1)[0]
    rig.clock.advance(hours=24)  # the wake adapter fired a day late
    stale = rig.start(purpose="scheduled", scheduled_day=run.day)
    assert stale["ok"] is False
    assert stale["error"]["code"] == "session.stale"
    run_tick(rig.app)
    assert repo.get_run(rig.ctx.db, run.handle).state is RunState.MISSED  # type: ignore[union-attr]
    assert run.handle not in [e["subject"] for e in pass_events(rig)]  # only today's is due
    today = rig.clock.now().date().isoformat()
    assert rig.start(purpose="scheduled", scheduled_day=today)["ok"]


def test_r10_a_scheduled_session_from_an_earlier_day_leaves_an_incomplete_run(
    rig: Rig,
) -> None:
    due_at_eight(rig)
    run = repo.recent_runs(rig.ctx.db, 1)[0]
    assert rig.start(purpose="scheduled", scheduled_day=run.day)["ok"]
    rig.clock.advance(hours=25)
    reply = rig.call("next")
    assert reply["ok"] is False
    assert reply["error"]["code"] == "session.stale"
    run_tick(rig.app)
    assert repo.get_run(rig.ctx.db, run.handle).state is RunState.INCOMPLETE  # type: ignore[union-attr]


@pytest.mark.usefixtures("legacy_report_layout")
def test_a_scheduled_session_that_ends_without_a_report_leaves_an_incomplete_run(
    rig: Rig,
) -> None:
    due_at_eight(rig)
    run = repo.recent_runs(rig.ctx.db, 1)[0]
    rig.start(purpose="scheduled", scheduled_day=run.day)
    rig.clock.advance(hours=5)  # the session idles out after four hours
    run_tick(rig.app)
    assert repo.get_run(rig.ctx.db, run.handle).state is RunState.INCOMPLETE  # type: ignore[union-attr]
    assert [r.text for r in read_reports(rig.ctx, run.handle)] == [INCOMPLETE_REPORT]
    run_tick(rig.app)
    assert len(read_reports(rig.ctx, run.handle)) == 1


@pytest.mark.usefixtures("legacy_report_layout")
def test_a_report_kept_before_any_scheduled_session_still_finishes_the_run(rig: Rig) -> None:
    due_at_eight(rig)
    run = repo.recent_runs(rig.ctx.db, 1)[0]
    rig.start()  # an interactive chat did the pass
    assert rig.call("keep", kind="artifact", owner=run.handle, reason="Pass report", text="Done.")[
        "ok"
    ]
    rig.clock.advance(minutes=40)  # the tick that notices comes later
    plan_runs(rig.ctx)
    finished = repo.get_run(rig.ctx.db, run.handle)
    assert finished is not None
    assert finished.state is RunState.FINISHED
    assert finished.finished_at == "2026-01-05T08:00:00Z"  # when the report was kept


def test_there_is_one_run_per_schedule_and_day(rig: Rig) -> None:
    due_at_eight(rig)
    rig.clock.advance(minutes=30)
    plan_runs(rig.ctx)
    plan_runs(rig.ctx)
    assert len(repo.recent_runs(rig.ctx.db, 10)) == 1
    rig.clock.advance(hours=24)
    plan_runs(rig.ctx)
    assert len(repo.recent_runs(rig.ctx.db, 10)) == 2


def test_a_schedule_applied_mid_day_records_no_pass_for_times_already_gone(rig: Rig) -> None:
    passes = [
        ScheduleSpec(name=name, kind=PassKind.MAIL, at_local=at, zone="UTC")
        for name, at in (("p0900", "09:00"), ("p1400", "14:00"), ("p1900", "19:00"))
    ]
    rig.clock.advance(hours=11)  # 17:00 on Monday 2026-01-05
    apply_schedules(rig.ctx, passes)
    run_tick(rig.app)
    assert states(rig) == []
    assert due_passes(rig.ctx) == []
    rig.clock.advance(hours=2)  # 19:00
    run_tick(rig.app)
    assert [(run.schedule, run.state.value) for run in repo.recent_runs(rig.ctx.db, 10)] == [
        ("p1900", "due")
    ]
    assert [p["schedule"] for p in due_passes(rig.ctx)] == ["p1900"]
