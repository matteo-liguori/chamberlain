"""Facts follow the actual pass and the agent's markdown supplies the whole daily report."""

import json
from dataclasses import replace

import pytest
from runs_rig import MAIL, Rig

from chamberlain.app.wiring import run_tick
from chamberlain.attention.repo import SyncFolder, save_sync_folder
from chamberlain.review import findings
from chamberlain.review import repo as review_repo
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
        ("Approve the quote", {"ask": "question"}),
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
    assert [fact.text for fact in report_facts(rig.ctx, run)] == []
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
    assert [fact.text for fact in report_facts(rig.ctx, run)] == [
        "This pass — email send confirmed: Quote accepted.",
        "This pass — filing: 4 filed",
    ]
    assert [fact.text for fact in report_facts(replace(rig.ctx, rehearsal=True), run)] == [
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
        "INSERT INTO source_health (source_id, state, checked_at, fresh_as_of, fix) "
        "VALUES (?, ?, ?, ?, ?)",
        (
            (MAIL, "sign_in_needed", now, fresh, "Sign in to Work mail again."),
            ("calendar:personal", "ok", now, now, None),
        ),
    )
    assert [fact.text for fact in report_facts(rig.ctx, run)] == [
        "Explain first — Work mail: it needs you to sign in again, "
        "last checked Mon 05 Jan 06:00, last confirmed fresh Mon 05 Jan 05:30. "
        "Sign in to Work mail again."
    ]


def test_concerns_settle_only_after_the_pass_receives_complete_lines_and_saves(rig: Rig) -> None:
    now = stamp(rig.clock)
    round_id = review_repo.insert_round(rig.ctx.db, now, 0)
    for text in ("A complete concern.", "A concern that spans the requested page boundary."):
        review_repo.add_finding(rig.ctx.db, round_id, "worrying", text, now)
    set_schedule(rig.ctx, ScheduleSpec("morning", PassKind.MAIL, "08:00", "UTC"))
    set_schedule(rig.ctx, ScheduleSpec("afternoon", PassKind.MAIL, "14:00", "UTC"))

    def start_pass(name: str) -> tuple[str, RunRow]:
        run_tick(rig.app)
        started = rig.start(purpose="scheduled", scheduled_day="2026-01-05")
        assert started["ok"], started
        run = repo.run_for_day(rig.ctx.db, name, "2026-01-05")
        assert run is not None
        assert run.state is RunState.RUNNING
        item = next(w for w in rig.call("next")["data"]["work"] if w["kind"] == "report.due")
        return item["next"]["args"]["handle"], run

    rig.clock.advance(hours=2)
    morning_outline, morning = start_pass("morning")
    morning_body = rig.call("open", handle=morning_outline, part="body")
    assert morning_body["ok"], morning_body
    assert morning_body["data"]["content"]["text"].count("Review concern") == 2

    # An unrelated chat can read the text and update the same report while the morning pass
    # remains active. That update cannot clear concerns offered to the scheduled session.
    scheduled_session = rig.session
    assert rig.start()["ok"]
    chat_body = rig.call("open", handle=morning_outline, part="body")
    assert chat_body["ok"], chat_body
    chat_update = rig.call(
        "keep", kind="artifact", owner=morning.handle, reason="Chat report", text="Chat update."
    )
    assert chat_update["ok"], chat_update
    assert len(findings.pending_concerns(rig.ctx)) == 2
    rig.session = scheduled_session

    rig.clock.advance(hours=6)
    afternoon_outline, afternoon = start_pass("afternoon")
    ended = repo.get_run(rig.ctx.db, morning.handle)
    assert ended is not None
    assert ended.state is RunState.INCOMPLETE
    assert len(findings.pending_concerns(rig.ctx)) == 2

    # Locate the line boundary without accidentally giving the scheduled pass the full read.
    second_text = "A concern that spans the requested page boundary."
    private_outline = compose.outline_body(
        rig.ctx,
        afternoon.handle,
        afternoon_outline,
        rig.app.context.services.artifacts.read_bytes(afternoon_outline).decode("utf-8"),
    )
    line_end = private_outline.text.index(second_text) + len(second_text)
    line_start = private_outline.concerns[1].start
    first = rig.call("open", handle=afternoon_outline, part="body", length=line_end - 5)
    assert first["ok"], first
    assert first["data"]["range"]["length"] == line_start
    assert "A complete concern." in first["data"]["content"]["text"]
    partial = rig.call("open", handle=afternoon_outline, part="body", offset=line_start, length=15)
    assert partial["ok"], partial
    assert partial["data"]["content"]["truncated"]

    # Saving marks the first concern offered to this run. It does not inspect the report prose.
    kept = rig.call(
        "keep",
        kind="artifact",
        owner=morning.handle,
        reason="Daily report",
        text="Afternoon update.",
    )
    assert kept["ok"], kept
    assert [text for _, text in findings.pending_concerns(rig.ctx)] == [second_text]
    remaining = rig.call("open", handle=afternoon_outline, part="body")
    assert remaining["ok"], remaining
    body = remaining["data"]["content"]["text"]
    assert "A complete concern." not in body
    assert second_text in body


def test_a_v2_report_whose_text_expired_says_so_like_v1(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    set_schedule(rig.ctx, ScheduleSpec("morning", PassKind.MAIL, "08:00", "UTC"))
    rig.clock.advance(hours=2)
    run_tick(rig.app)
    assert rig.start(purpose="scheduled", scheduled_day="2026-01-05")["ok"]
    run = repo.recent_runs(rig.ctx.db, 1)[0]
    assert rig.call("keep", kind="artifact", owner=run.handle, reason="Report", text="Text.")["ok"]
    monkeypatch.setattr(compose, "read_reports", lambda ctx, handle: [])
    report = compose.read_composed(rig.ctx, run)
    assert report is not None
    assert report["version"] == 2
    assert report["note"] == "The assistant's written part of this report has expired."


def test_a_pass_started_late_or_after_a_missed_one_has_no_timing_line(rig: Rig) -> None:
    set_schedule(rig.ctx, ScheduleSpec("noon", PassKind.MAIL, "12:00", "UTC"))
    repo.insert_run(
        rig.ctx.db,
        handle="r3",
        schedule="noon",
        day="2026-01-05",
        state="missed",
        due_at="2026-01-05T12:00:00Z",
        finished_at="2026-01-05T13:00:00Z",
    )
    late = RunRow(
        "r2", "afternoon", "2026-01-05", RunState.RUNNING,
        "2026-01-05T14:00:00Z", "2026-01-05T14:31:00Z", None, None,
    )  # fmt: skip
    assert [f.text for f in report_facts(rig.ctx, late)] == []


def test_a_cleared_sync_gap_is_not_in_the_facts_but_an_unresolved_one_is(rig: Rig) -> None:
    now = stamp(rig.clock)
    run = RunRow("run_today", "morning", "2026-01-05", RunState.RUNNING, now, now, None, None)
    rig.ctx.db.execute(
        "INSERT INTO sources (id, kind, connector, label, created_at, updated_at) "
        "VALUES (?, 'mail', 'fake', 'Work mail', ?, ?)",
        (MAIL, now, now),
    )
    rig.ctx.db.execute(
        "INSERT INTO source_health (source_id, state, checked_at, fresh_as_of) "
        "VALUES (?, 'ok', ?, ?)",
        (MAIL, now, now),
    )
    rig.ctx.db.execute(
        "INSERT INTO mail_watermarks (source_id, covered_through, watching_since) VALUES (?, ?, ?)",
        (MAIL, now, now),
    )

    def folder(name: str, failure: str) -> None:
        save_sync_folder(
            rig.ctx.db,
            MAIL,
            SyncFolder(name.lower(), name, "other", now, now, failure, now if failure else None),
        )

    folder("Archive", "failed")
    folder("Receipts", "failed")
    text = " ".join(f.text for f in report_facts(rig.ctx, run))
    assert "Archive" in text
    assert "Receipts" in text
    folder("Receipts", "")  # synced on a retry during the pass
    text = " ".join(f.text for f in report_facts(rig.ctx, run))
    assert "Archive" in text
    assert "Receipts" not in text
    folder("Archive", "")
    assert not [f for f in report_facts(rig.ctx, run) if "sync" in f.text]
