"""The report is the viewer's front page (docs/contracts/06-memory.md, "The pass report").

Two scenarios over the real wired app and the fake world:

- a scheduled pass runs, the agent is told when its report is due, keeps only its own section, and
  the front page shows the owner's layout with the harness's sections filled in;
- the calendar's own actions: categories from the agent, local events, and the owner's
  acknowledgement of an important appointment.
"""

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from viewer_rig import CALENDAR, MAIL, Rig

from chamberlain import codeprint
from chamberlain.app.wiring import run_tick
from chamberlain.attention.repo import end_session
from chamberlain.domain.calendar import EventFields
from chamberlain.domain.capabilities import HealthState
from chamberlain.domain.intents import MailSend
from chamberlain.domain.timefmt import ts
from chamberlain.memory import labels, upkeep
from chamberlain.runs import repo as runs_repo
from chamberlain.runs.models import PassKind
from chamberlain.runs.schedule import ScheduleSpec, set_schedule
from chamberlain.runs.template import private_path
from chamberlain.surface.viewer.presence import queue_grant

MORNING = ScheduleSpec("morning", PassKind.MAIL, "08:00", "UTC")


def get(rig: Rig, path: str) -> dict[str, Any]:
    reply = rig.call("GET", path)
    assert reply.status == 200, reply.body
    return reply.body


def post(
    rig: Rig, path: str, body: dict[str, Any] | None = None, status: int = 200
) -> dict[str, Any]:
    reply = rig.call("POST", path, body or {})
    assert reply.status == status, reply.body
    return reply.body


def tools(rig: Rig, tool: str, **request: Any) -> Any:
    reply = rig.app.call(tool, request)
    assert reply.ok, reply.error
    return reply


def add_sources(rig: Rig) -> None:
    for source, kind in ((MAIL, "mail"), (CALENDAR, "calendar")):
        rig.ctx.db.execute(
            "INSERT INTO sources (id, kind, connector, label, created_at, updated_at) "
            "VALUES (?, ?, 'fake', ?, '2026-01-01T00:00:00Z', '2026-01-01T00:00:00Z')",
            (source, kind, f"{kind.title()} test"),
        )


def test_presence_reports_new_pending_pass_asks_independently_of_the_grant_handoff(
    rig: Rig,
) -> None:
    chat = tools(rig, "start", agent="test").data.session
    card = tools(rig, "card", session=chat, op="create", fields={"title": "Trip"}).data.card.handle

    def ask(session: str, title: str, snooze_until: str | None = None) -> str:
        added = tools(
            rig,
            "card",
            session=session,
            op="add_action",
            card=card,
            action_fields={"title": title, "for_owner": True, "snooze_until": snooze_until},
        )
        return str(added.data.action.handle)

    ask(chat, "Earlier question")
    set_schedule(rig.ctx, ScheduleSpec("morning", PassKind.MAIL, "10:00", "UTC"))
    rig.clock.advance(hours=1)
    run_tick(rig.app)
    [run] = runs_repo.recent_runs(rig.ctx.db, 1)
    started = tools(rig, "start", agent="test", purpose="scheduled", scheduled_day=run.day)
    session = started.data.session
    waiting = ask(session, "Where should we stay?")
    ask(session, "Choose the train", snooze_until=ts(rig.clock.now() + timedelta(hours=2)))
    resolve = f"/api/owner/{waiting}/done"
    assert post(rig, "/api/presence") == {"grant": None}

    tools(
        rig,
        "keep",
        session=session,
        kind="artifact",
        owner=run.handle,
        reason="Report",
        text="Done.",
    )
    run_tick(rig.app)
    queue_grant(rig.ctx.data_root, "grt_ab12")
    assert post(rig, "/api/presence") == {"grant": "grt_ab12", "owner_passes": {run.handle: 1}}
    assert post(rig, "/api/presence") == {"grant": None, "owner_passes": {run.handle: 1}}
    current = get(rig, f"/api/owner/{waiting}")["card"]
    post(rig, resolve, {"version": current["version"]})
    assert post(rig, "/api/presence") == {"grant": None}
    rig.clock.advance(hours=2)
    assert post(rig, "/api/presence") == {"grant": None, "owner_passes": {run.handle: 1}}


def important_reminder(
    rig: Rig, session: str, title: str, days: int, snooze_back_days: int, important: bool = True
) -> str:
    card = tools(rig, "card", session=session, op="create", fields={"title": "Dentist"})
    handle = card.data.card.handle
    start = rig.clock.now() + timedelta(days=days)
    added = tools(
        rig,
        "card",
        session=session,
        op="add_action",
        card=handle,
        action_fields={
            "title": title,
            "important": important,
            "due_at": start.strftime("%Y-%m-%dT%H:%M:%SZ"),
            "snooze_until": (rig.clock.now() - timedelta(days=snooze_back_days)).strftime(
                "%Y-%m-%dT%H:%M:%SZ"
            ),
        },
    )
    return str(added.data.action.handle)


def test_a_scheduled_pass_ends_with_the_owners_report_as_the_front_page(rig: Rig) -> None:
    add_sources(rig)
    layout = private_path(rig.ctx.data_root)
    layout.parent.mkdir(parents=True, exist_ok=True)
    layout.write_text(
        """version: 1
title: 'Mail check {date}'
slots:
  - {id: access_problems, by: harness, heading: Access problems, style: red}
  - {id: important_appointments, by: harness, heading: Important appointments, style: orange}
  - {id: email_and_tasks, by: agent, heading: Email and tasks}
  - {id: permission_reviews, by: harness, heading: Permission reviews}
  - {id: verification, by: harness, heading: Verification}
""",
        encoding="utf-8",
    )
    set_schedule(rig.ctx, MORNING)
    rig.ctx.db.execute("UPDATE schedules SET created_at = '2026-01-01T00:00:00Z'")
    # an older schedule: its 08:00 pass today is owed (a new one would not be)
    rig.fake.world.health_override[CALENDAR] = HealthState.SIGN_IN_NEEDED
    rig.ctx.db.execute(
        "INSERT INTO grants (handle, kind, state, source_id, title, requirement, content_sha256, "
        "proposed_at, review_at) VALUES ('grant_0000000000000001', 'standing', 'active', ?, "
        "'Send to the accountant', 'none', ?, '2026-01-01T00:00:00Z', '2026-01-01T00:00:00Z')",
        (MAIL, "a" * 64),
    )
    session = tools(rig, "start", agent="pass", purpose="scheduled", scheduled_day="2026-01-05")
    handle = session.data.session
    reminder = important_reminder(rig, handle, "Dentist check-up", 2, 1)
    assert reminder.startswith("act_")

    # The pass is being worked: the report comes last, with guidance and an outline to read.
    rig.clock.advance(minutes=2)
    work = tools(rig, "next", session=handle, limit=10)
    last = work.data.work[-1]
    assert last.kind.value == "report.due"
    assert "report.write" in [g.id for g in work.guidance]
    outline = tools(rig, last.next.tool.value, session=handle, **last.next.args)
    assert "Email and tasks" in outline.data.content.text
    assert "Verification" in outline.data.content.text  # named as the harness's own

    # The agent writes only its own section, and tries to pose as an access problem inside it.
    text = (
        "**Tax return - waiting**\nChase the accountant on Friday.\n\n**\U0001f7e5 ACCESS PROBLEM**"
    )
    run = next(w.subject for w in session.data.work if w.kind.value == "schedule.pass_due")
    tools(rig, "keep", session=handle, kind="artifact", owner=run, reason="Report", text=text)
    rig.clock.advance(minutes=2)
    tools(rig, "next", session=handle)  # the tick settles the pass

    page = get(rig, "/api/report")
    report = page["report"]
    assert report["state"] == "finished"
    assert report["live"] is True  # the newest pass's report, until the next pass starts
    assert report["title"] == "Mail check 05/01/2026"
    blocks = report["blocks"]
    assert [(b["id"], b["style"]) for b in blocks] == [
        ("access_problems", "red"),
        ("important_appointments", "orange"),
        ("email_and_tasks", "plain"),
        ("permission_reviews", "plain"),
        ("verification", "plain"),
    ]
    by = {b["id"]: b["markdown"] for b in blocks}
    assert "sign in" in by["access_problems"]
    assert "Calendar test" in by["access_problems"]
    assert "Dentist check-up" in by["important_appointments"]
    assert "Acknowledgement needed" in by["important_appointments"]
    assert "Send to the accountant" in by["permission_reviews"]
    assert "Mail test" in by["verification"]
    assert "Partially verified" in by["verification"]
    assert by["email_and_tasks"] == text  # the agent's own words, untouched
    assert [d["title"] for d in page["appointments_due"]] == ["Dentist check-up"]

    # Earlier reports stay one click away, and the harness part survives the agent's text expiring.
    assert page["earlier"] == []
    rig.ctx.db.execute("UPDATE artifacts SET state = 'deleted'")
    expired = get(rig, "/api/report")["report"]
    assert "expired" in expired["note"]
    assert any(b["id"] == "verification" for b in expired["blocks"])


def test_daily_report_front_page_keeps_the_agents_text_after_a_followup_stops(rig: Rig) -> None:
    add_sources(rig)
    set_schedule(rig.ctx, MORNING)
    set_schedule(rig.ctx, ScheduleSpec("afternoon", PassKind.MAIL, "14:00", "UTC"))
    rig.ctx.db.execute("UPDATE schedules SET created_at = '2026-01-01T00:00:00Z'")

    day = "2026-01-05"
    morning = tools(rig, "start", agent="morning", purpose="scheduled", scheduled_day=day)
    run_tick(rig.app)
    owner = runs_repo.run_for_day(rig.ctx.db, "morning", day)
    assert owner is not None
    page = get(rig, "/api/report")
    assert page["day"] == day
    assert page["report"] is None
    assert [(p["schedule"], p["state"], p["started_at"]) for p in page["passes"]] == [
        ("morning", "running", "2026-01-05T09:00:00Z")
    ]

    session = morning.data.session
    card = tools(rig, "card", session=session, op="create", fields={"title": "Boiler"})
    card_handle = card.data.card.handle
    asked = tools(
        rig,
        "card",
        session=session,
        op="add_action",
        card=card_handle,
        action_fields={"title": "Approve the reply", "for_owner": True},
    )
    action = asked.data.action.handle
    held = rig.engine().propose_intent(
        MailSend(source=MAIL, to=("owner@example.org",), subject="Boiler", body="A held reply."),
        hold_for=action,
    )
    assert held.grant is not None
    text = "## Today in brief\nThe repair estimate arrived."
    tools(
        rig,
        "keep",
        session=session,
        kind="artifact",
        owner=owner.handle,
        reason="Report",
        text=text,
    )
    run_tick(rig.app)

    rig.clock.advance(hours=5)
    afternoon = tools(rig, "start", agent="afternoon", purpose="scheduled", scheduled_day=day)
    run_tick(rig.app)
    assert get(rig, "/api/report")["passes"] == []
    rig.clock.advance(minutes=6)
    end_session(rig.ctx.db, afternoon.data.session, ts(rig.clock.now()))
    run_tick(rig.app)

    page = get(rig, "/api/report")
    assert [(p["schedule"], p["state"], p["finished_at"]) for p in page["passes"]] == [
        ("afternoon", "incomplete", "2026-01-05T14:06:00Z")
    ]
    assert page["passes"][0]["write_activity"] is False
    [ask] = page["needs_you"]
    assert (ask["card"], ask["title"]) == (card_handle, "Approve the reply")
    assert [grant["handle"] for grant in ask["held_replies"]] == [held.grant.handle]
    assert [c["handle"] for c in get(rig, f"/api/cards?card={card_handle}")["cards"]] == [
        card_handle
    ]
    history = get(rig, f"/api/reports?day={day}")
    assert history["passes"] == page["passes"]
    [report] = [run["report"] for run in history["runs"] if run["report"]]
    assert (report["version"], report["updated_at"], report["updated_by"]) == (
        2,
        "2026-01-05T09:00:00Z",
        "morning",
    )
    assert [(b["by"], b["markdown"]) for b in report["blocks"]] == [("agent", text)]


def test_missed_pass_appears_on_a_day_without_report_text(rig: Rig) -> None:
    set_schedule(rig.ctx, ScheduleSpec("morning", PassKind.MAIL, "09:05", "UTC"))
    rig.clock.advance(hours=7)
    run_tick(rig.app)

    page = get(rig, "/api/report")
    assert page["report"] is None
    assert "2026-01-05" in page["report_days"]
    [missed] = page["passes"]
    assert (missed["schedule"], missed["state"], missed["due_at"]) == (
        "morning",
        "missed",
        "2026-01-05T09:05:00Z",
    )
    assert missed.get("run_again") is None
    assert get(rig, "/api/reports?day=2026-01-05")["passes"] == [missed]


def test_categories_local_events_and_the_owners_acknowledgement(rig: Rig) -> None:
    add_sources(rig)
    start = datetime(2026, 1, 6, 10, 0, tzinfo=UTC)
    rig.fake.calendar.add_event(
        CALENDAR, EventFields(title="Appt 4471", start=start, end=start + timedelta(hours=1))
    )
    session = tools(rig, "start", agent="agent").data.session

    # The agent gives an event a category and a clearer title; the viewer shows both.
    found = tools(rig, "find", session=session, scope="calendar", query="Appt").data.hits
    event = found[0].handle
    bad = rig.app.call(
        "keep", {"session": session, "kind": "label", "owner": event, "reason": "r", "text": "fun"}
    )
    assert not bad.ok
    tools(
        rig,
        "keep",
        session=session,
        kind="label",
        owner=event,
        reason="Review",
        text="health | Dentist with Imogen",
    )
    window = get(rig, "/api/calendar?start=2026-01-03&until=2026-01-10")
    shown = next(e for e in window["events"] if e["title"] == "Appt 4471")
    assert (shown["category"], shown["display_title"]) == ("health", "Dentist with Imogen")
    assert "health" in [c["id"] for c in window["categories"]]

    # The owner adds a local event in the viewer; a double click saves once; no calendar changes.
    local = {
        "title": "Plumber",
        "start": "2026-01-07T09:00",
        "end": "2026-01-07T10:00",
        "all_day": False,
        "location": "https://example.org/join",
        "key": "k-1",
    }
    saved = post(rig, "/api/local-events", local)["event"]
    post(rig, "/api/local-events", local)
    post(rig, "/api/local-events", {**local, "title": "Other"}, status=400)
    window = get(rig, "/api/calendar?start=2026-01-03&until=2026-01-10")
    mine = [e for e in window["events"] if e["local"]]
    assert [(e["title"], e["url"], e["start_time"]) for e in mine] == [
        ("Plumber", "https://example.org/join", "09:00")
    ]
    assert len(rig.fake.calendar.events(CALENDAR, _window(), None).items) == 1
    post(rig, f"/api/local-events/{saved['id']}/remove")
    assert [
        e
        for e in get(rig, "/api/calendar?start=2026-01-03&until=2026-01-10")["events"]
        if e["local"]
    ] == []

    # An important appointment waits for the owner; only the viewer's route can acknowledge it.
    waiting = important_reminder(rig, session, "Dentist", 1, 1)
    ordinary = important_reminder(rig, session, "Pay the bill", 1, 1, important=False)
    marks = get(rig, "/api/calendar?start=2026-01-03&until=2026-01-10")
    assert [(m["title"], m["due"]) for m in marks["important"]] == [("Dentist", True)]
    assert [d["title"] for d in marks["dated"]] == ["Pay the bill"]
    post(rig, f"/api/appointments/{ordinary}/acknowledge", status=400)  # not an important one
    assert (
        rig.call("POST", f"/api/appointments/{waiting}/acknowledge", {}, token="wrong").status
        == 403
    )
    post(rig, f"/api/appointments/{waiting}/acknowledge")
    assert rig.rows("SELECT state FROM actions WHERE handle = ?", waiting)[0]["state"] == "done"
    audited = rig.rows("SELECT actor FROM audit_log WHERE kind = 'appointment.acknowledged'")
    assert [r["actor"] for r in audited] == ["human:viewer"]
    post(rig, f"/api/appointments/{waiting}/acknowledge", status=400)  # nothing left to acknowledge
    assert get(rig, "/api/report")["appointments_due"] == []


def _window() -> Any:
    from chamberlain.domain.calendar import CalendarQuery

    return CalendarQuery(
        start=datetime(2026, 1, 1, tzinfo=UTC), end=datetime(2026, 2, 1, tzinfo=UTC), limit=50
    )


def test_reminders_of_one_date_are_one_mark_one_popup_and_one_acknowledgement(rig: Rig) -> None:
    add_sources(rig)
    session = tools(rig, "start", agent="agent").data.session
    card = tools(rig, "card", session=session, op="create", fields={"title": "Dates"})
    handle = card.data.card.handle
    start = (rig.clock.now() + timedelta(days=5)).strftime("%Y-%m-%dT%H:%M:%SZ")
    stamp = "%Y-%m-%dT%H:%M:%SZ"
    for words, back in (("three weeks", 3), ("two weeks", 1), ("one week", -2)):
        tools(
            rig,
            "card",
            session=session,
            op="add_action",
            card=handle,
            action_fields={
                "title": f"Party: The party is {words} away, on 11 January. "
                "Acknowledge this reminder when seen.",
                "important": True,
                "due_at": start,
                "snooze_until": (rig.clock.now() - timedelta(days=back)).strftime(stamp),
            },
        )
    marks = get(rig, "/api/calendar?start=2026-01-03&until=2026-01-17")["important"]
    assert len(marks) == 1, "three reminders, one date"
    [mark] = marks
    assert (mark["title"], mark["due"]) == ("The party", True)
    assert [r["due"] for r in mark["reminders"]] == [True, True, False]
    [popup] = get(rig, "/api/report")["appointments_due"]
    assert popup["action"] == mark["action"]

    post(rig, f"/api/appointments/{mark['action']}/acknowledge")
    states = [
        r["state"]
        for r in rig.rows("SELECT state FROM actions WHERE card = ? ORDER BY snooze_until", handle)
    ]
    assert states == ["done", "done", "open"], "both due reminders are cleared; the later one stays"
    assert get(rig, "/api/report")["appointments_due"] == []
    [later] = get(rig, "/api/calendar?start=2026-01-03&until=2026-01-17")["important"]
    assert later["due"] is False
    assert later["next_reminder"] is not None


def test_snoozed_owner_ask_returns_after_seen_until_the_owner_answers(rig: Rig) -> None:
    session = tools(rig, "start").data.session
    card = tools(rig, "card", session=session, op="create", fields={"title": "Materials"})
    wake = rig.clock.now() + timedelta(days=1)
    added = tools(
        rig,
        "card",
        session=session,
        op="add_action",
        card=card.data.card.handle,
        action_fields={
            "title": "Choose the floor colour",
            "for_owner": True,
            "snooze_until": ts(wake),
        },
    )
    action = added.data.action

    def scheduled() -> Any:
        return tools(rig, "start", purpose="scheduled").data

    before = scheduled()
    assert before.waiting_for_you is None
    assert all(w.subject != action.handle for w in before.work)
    assert get(rig, "/api/owner")["cards"] == []

    rig.clock.set(wake)
    first = scheduled()
    [alert] = [w for w in first.work if w.subject == action.handle]
    assert alert.kind.value == "reminder.due"
    assert alert.next.args == {"handle": card.data.card.handle, "part": "summary"}
    [ask] = first.waiting_for_you
    assert ask.action == action.handle
    handled = tools(rig, "next", session=first.session, handled=[alert.event])
    assert all(w.subject != action.handle for w in handled.data.work)
    resumed = tools(rig, "start", resume=first.session, purpose="scheduled")
    [seen_again] = [w for w in resumed.data.work if w.subject == action.handle]
    tools(rig, "next", session=first.session, handled=[seen_again.event])

    second = scheduled()
    [again] = [w for w in second.work if w.subject == action.handle]
    assert again.event != alert.event
    [pending] = get(rig, "/api/owner")["cards"]
    post(
        rig,
        f"/api/owner/{action.handle}/answer",
        {"version": pending["version"], "answer": "The owner chose ivory."},
    )
    settled = scheduled()
    assert settled.waiting_for_you is None
    assert [w.kind.value for w in settled.work if w.subject == action.handle] == [
        "owner.action_answered"
    ]


def test_important_appointment_milestones_return_until_acknowledged_or_started(rig: Rig) -> None:
    rig.fake.mail.add_message(
        MAIL,
        internet_message_id="<check-up@example.org>",
        subject="Dentist check-up",
        body="Your check-up is on 14 January at 09:00.",
    )
    session = tools(rig, "start", purpose="scheduled").data.session
    found = tools(rig, "find", session=session, scope="mail", query="Dentist check-up")
    assert "Dentist check-up" in found.model_dump_json()
    card = tools(rig, "card", session=session, op="create", fields={"title": "Dental care"})
    card_handle = card.data.card.handle
    start = rig.clock.now() + timedelta(days=9)
    midnight = start.replace(hour=0)
    milestones = [midnight - timedelta(days=days) for days in (5, 2, 1, 0)]
    reminders: list[str] = []
    for milestone in milestones:
        saved = tools(
            rig,
            "card",
            session=session,
            op="add_action",
            card=card_handle,
            action_fields={
                "title": "Dentist check-up",
                "due_at": ts(start),
                "snooze_until": ts(milestone),
                "important": True,
            },
        )
        action = saved.data.action
        assert action.snooze_until == milestone
        reminders.append(action.handle)
        if milestone == milestones[0]:
            [rule] = [g for g in saved.guidance if g.id == "appointments.important"]
            assert "local midnight five, two and one calendar days" in rule.text
            assert "on the day itself" in rule.text

    calendar = "/api/calendar?start=2026-01-05&until=2026-01-18"
    [marker] = get(rig, calendar)["important"]
    assert marker["due"] is False
    assert [item["at"] for item in marker["reminders"]] == [ts(m) for m in milestones]

    def scheduled_reminders() -> tuple[str, list[Any]]:
        data = tools(rig, "start", purpose="scheduled").data
        return data.session, [w for w in data.work if w.subject in reminders]

    rig.clock.set(milestones[0])
    _, first = scheduled_reminders()
    assert [w.subject for w in first] == reminders[:1]
    post(rig, f"/api/appointments/{reminders[0]}/acknowledge")

    rig.clock.set(milestones[1])
    session, second = scheduled_reminders()
    [alert] = second
    assert alert.subject == reminders[1]
    assert alert.kind.value == "reminder.due"
    tools(rig, "next", session=session, handled=[alert.event])
    _, second_again = scheduled_reminders()
    [again] = second_again
    assert again.subject == alert.subject
    assert again.event != alert.event
    [popup] = get(rig, "/api/report")["appointments_due"]
    assert popup["action"] == reminders[1]

    rig.clock.set(milestones[2])
    _, third = scheduled_reminders()
    assert {w.subject for w in third} == set(reminders[1:3])
    post(rig, f"/api/appointments/{reminders[2]}/acknowledge")
    assert get(rig, "/api/report")["appointments_due"] == []

    rig.clock.set(milestones[3])
    session, day_of = scheduled_reminders()
    assert [w.subject for w in day_of] == reminders[3:]
    cancelled = important_reminder(rig, session, "Eye check-up", 1, 0)
    tools(
        rig,
        "card",
        session=session,
        op="finish_action",
        action=cancelled,
        outcome="The clinic cancelled the appointment.",
    )
    assert [item["action"] for item in get(rig, "/api/report")["appointments_due"]] == reminders[3:]
    assert all(
        item.subject != cancelled for item in tools(rig, "start", purpose="scheduled").data.work
    )

    due = important_reminder(rig, session, "Ordinary appointment paperwork", 0, 0, important=False)
    rig.clock.set(start)
    _, started = scheduled_reminders()
    assert started == []
    assert get(rig, "/api/report")["appointments_due"] == []
    assert get(rig, calendar)["important"] == []
    assert [item["action"] for item in get(rig, calendar)["dated"]] == [due]
    data = tools(rig, "start", purpose="scheduled").data
    assert any(w.subject == due and w.kind.value == "action.due" for w in data.work)
    post(rig, f"/api/appointments/{reminders[3]}/acknowledge", status=400)


def test_the_front_page_shows_the_cached_upkeep_line_and_an_update_note_without_reading_calendars(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert get(rig, "/api/report")["upkeep"] is None
    assert get(rig, "/api/report")["restart_needed"] is None
    seen = []
    monkeypatch.setattr(
        labels,
        "unlabelled_events",
        lambda ctx: seen.append(1) or labels.UnlabelledRead((), 0, True),
    )
    line = upkeep.record_line(rig.ctx)  # report time: the only place the calendars are read
    assert line is not None
    assert line.startswith("Upkeep: 0 open cards")
    seen.clear()

    shown = get(rig, "/api/report")
    assert shown["upkeep"]["line"] == line
    assert seen == []  # drawing the page reads no calendar
    monkeypatch.setattr(codeprint, "STARTED", "git:old")
    monkeypatch.setattr(codeprint, "read", lambda: "git:new")
    note = get(rig, "/api/report")["restart_needed"]
    assert "viewer" in note
    assert "Codex" not in note
    assert "Claude" not in note
    assert "tool server" not in note
