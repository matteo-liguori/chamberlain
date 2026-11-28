"""Facts follow the actual pass and the agent's markdown supplies the whole daily report."""

import json
from dataclasses import replace

from runs_rig import MAIL, Rig

from chamberlain.app.wiring import run_tick
from chamberlain.runs import compose, repo
from chamberlain.runs.facts import report_facts
from chamberlain.runs.models import PassKind, RunRow, RunState
from chamberlain.runs.schedule import ScheduleSpec, set_schedule
from chamberlain.runs.template import ReportGuide, load_template
from chamberlain.store.migrate import stamp


def test_outline_adds_facts_after_work_has_started_and_report_draws_agent_text(rig: Rig) -> None:
    template, problem = load_template(rig.ctx.data_root)
    assert isinstance(template, ReportGuide)
    assert problem is None
    set_schedule(rig.ctx, ScheduleSpec("morning", PassKind.MAIL, "08:00", "UTC"))
    rig.clock.advance(hours=2)
    run_tick(rig.app)
    assert rig.start(purpose="scheduled", scheduled_day="2026-01-05")["ok"]
    assert rig.call("next")["ok"]
    run = repo.recent_runs(rig.ctx.db, 1)[0]
    outline = repo.outline_handle(rig.ctx.db, run.handle)
    assert outline is not None

    card = rig.call("card", op="create", fields={"title": "Boiler repair"})
    assert card["ok"]
    handle = card["data"]["card"]["handle"]
    for title, extra in (
        ("Approve the quote", {"for_owner": True}),
        ("Chase the landlord", {"due_at": "2026-01-05T07:00:00Z"}),
        (
            "Snoozed follow-up",
            {
                "due_at": "2026-01-05T07:00:00Z",
                "snooze_until": "2026-01-05T10:00:00Z",
            },
        ),
    ):
        assert rig.call(
            "card", op="add_action", card=handle, action_fields={"title": title, **extra}
        )["ok"]
    reply = rig.call("open", handle=outline, part="body")
    body = reply["data"]["content"]["text"]
    assert "Needs owner — Boiler repair: Approve the quote" in body
    assert "Overdue action — Boiler repair: Chase the landlord" in body
    assert "Snoozed follow-up" not in body

    text = "## My decision today\n\nI would approve one quote."
    assert rig.call("keep", kind="artifact", owner=run.handle, reason="Report", text=text)["ok"]
    report = compose.read_composed(rig.ctx, run)
    assert report is not None
    assert report["version"] == 2
    assert report["blocks"] == [
        {
            "id": "report",
            "by": "agent",
            "heading": "",
            "style": "plain",
            "mark": "",
            "markdown": text,
        }
    ]


def _write(rig: Rig, key: str, kind: str, at: str, *, detail: str = "", count: int = 0) -> None:
    rig.ctx.db.execute(
        "INSERT INTO operations (handle, idempotency_key, kind, source_id, state, intent_sha256, "
        "intent_json, receipt_json, created_at, updated_at, settled_at) "
        "VALUES (?, ?, ?, ?, 'confirmed', ?, ?, ?, ?, ?, ?)",
        (
            key,
            key,
            kind,
            MAIL,
            "a" * 64,
            json.dumps({"subject": detail}),
            json.dumps({"summary": {"items_ok": count}}),
            at,
            at,
            at,
        ),
    )


def test_facts_count_messages_in_this_pass_and_distinguish_simulated_writes(rig: Rig) -> None:
    now = stamp(rig.clock)
    prior = "2026-01-05T05:00:00Z"
    run = RunRow("run_today", "morning", "2026-01-05", RunState.RUNNING, now, now, None, None)
    assert report_facts(rig.ctx, run) == []
    _write(rig, "old", "mail.send", prior, detail="Previous pass")
    _write(rig, "send", "mail.send", now, detail="Quote accepted")
    _write(rig, "batch", "mail.move", now, count=4)
    _write(rig, "sim", "mail.send", now, detail="Rehearsed reply")
    rig.ctx.db.execute(
        "INSERT INTO rehearsal_writes (operation, kind, source, summary_json, receipt_json, at) "
        "VALUES ('sim', 'mail.send', ?, ?, '{}', ?)",
        (
            MAIL,
            json.dumps({"summary": "Would send rehearsed reply", "count": 1, "recipients": []}),
            now,
        ),
    )
    assert report_facts(rig.ctx, run) == [
        "This pass — email send confirmed: Quote accepted.",
        "This pass — filing: 4 filed",
    ]
    assert report_facts(replace(rig.ctx, rehearsal=True), run) == [
        "Simulated this pass — Would send rehearsed reply."
    ]


def test_facts_explain_only_source_coverage_problems_with_time_and_cause(rig: Rig) -> None:
    now = stamp(rig.clock)
    fresh = "2026-01-05T05:30:00Z"
    run = RunRow("run_today", "morning", "2026-01-05", RunState.RUNNING, now, now, None, None)
    for source, label in ((MAIL, "Work mail"), ("calendar:personal", "Personal calendar")):
        rig.ctx.db.execute(
            "INSERT INTO sources (id, kind, connector, label, created_at, updated_at) "
            "VALUES (?, ?, 'fake', ?, ?, ?)",
            (source, source.partition(":")[0], label, now, now),
        )
    rig.ctx.db.executemany(
        "INSERT INTO source_health VALUES (?, ?, ?, ?)",
        ((MAIL, "sign_in_needed", now, fresh), ("calendar:personal", "ok", now, now)),
    )
    assert report_facts(rig.ctx, run) == [
        "Explain first — Work mail: it needs you to sign in again, "
        "last checked Mon 05 Jan 06:00, last confirmed fresh Mon 05 Jan 05:30."
    ]
