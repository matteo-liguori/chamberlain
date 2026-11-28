"""Reported mail is marked read only with the option AND the owner's confirmed standing grant.

Contract: docs/contracts/04-writes.md (W-43) and 05-grants.md (G-24). Fake world only.
"""

from collections.abc import Mapping

import pytest
from runs_rig import MAIL, Rig

from chamberlain.app.wiring import run_tick
from chamberlain.domain.grants import GrantState
from chamberlain.domain.handles import HandleKind
from chamberlain.domain.operations import DispatchResult, Prepared
from chamberlain.domain.read_state import ReadStateConfig
from chamberlain.runs import plan
from chamberlain.runs import repo as runs_repo
from chamberlain.runs.models import PassKind, RunState
from chamberlain.runs.schedule import ScheduleSpec, set_schedule
from chamberlain.store.migrate import stamp
from chamberlain.store.schema import READ_STATE_KEY, set_state
from chamberlain.writes import read_state, repo
from chamberlain.writes.confirm import confirm_grant
from chamberlain.writes.models import WritePolicy

MORNING = ScheduleSpec("morning", PassKind.MAIL, "08:00", "UTC")


def _grant(rig: Rig) -> list[str]:
    return read_state.propose_missing(
        rig.ctx.db, rig.clock, rig.ctx.services.audit, [MAIL], policy=rig.ctx.write_policy
    )


def _enable_report_reads(rig: Rig) -> None:
    set_state(
        rig.ctx.db,
        rig.clock,
        READ_STATE_KEY,
        ReadStateConfig(reporting_marks_read=True).model_dump_json(),
    )
    (handle,) = _grant(rig)
    row = repo.get_grant(rig.ctx.db, handle)
    assert row is not None
    confirm_grant(rig.ctx, handle, {"content_sha256": row.content_sha256}, WritePolicy())


@pytest.mark.parametrize(
    "case", ["option off", "option on, no grant", "option on, grant", "covered, partial result"]
)
def test_reported_mail_is_marked_read_only_with_the_option_and_the_owners_grant(
    rig: Rig, case: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    db = rig.ctx.db
    on = case != "option off"
    set_state(
        db, rig.clock, READ_STATE_KEY, ReadStateConfig(reporting_marks_read=on).model_dump_json()
    )
    covered = case in ("option on, grant", "covered, partial result")
    if covered:
        (handle,) = _grant(rig)
        row = repo.get_grant(db, handle)
        assert row is not None
        confirm_grant(rig.ctx, handle, {"content_sha256": row.content_sha256}, WritePolicy())

    handled = [
        rig.fake.mail.add_message(MAIL, internet_message_id=f"<seen{n}@x>") for n in range(2)
    ]
    set_schedule(rig.ctx, MORNING)
    rig.clock.advance(hours=2)  # 08:00 on the pass day
    run_tick(rig.app)
    run = runs_repo.recent_runs(db, 1)[0]
    started = rig.start(purpose="scheduled", scheduled_day=run.day)
    item = next(w for w in started["data"]["work"] if w["kind"] == "mail.new_unmatched")
    hits = rig.call("find", **item["next"]["args"])["data"]["hits"]
    assert len(hits) == 2
    assert rig.call(
        "next",
        handled=[item["event"]],
        mail_decisions=[{"message": hit["handle"], "disposition": "handled"} for hit in hits],
    )["ok"]
    rig.clock.advance(minutes=1)
    late = rig.fake.mail.add_message(MAIL, internet_message_id="<late@x>")  # arrives after
    assert rig.call(
        "keep", kind="artifact", owner=run.handle, reason="Morning report", text="2 new."
    )["ok"]
    if case == "covered, partial result":
        original = rig.fake.mail.dispatch

        def dispatch(
            prepared: Prepared, key: str, attachments: Mapping[str, bytes]
        ) -> DispatchResult:
            rig.fake.world.mail[MAIL] = [
                m for m in rig.fake.world.mail[MAIL] if m.internet_message_id != "<seen1@x>"
            ]
            return original(prepared, key, attachments)

        monkeypatch.setattr(rig.fake.mail, "dispatch", dispatch)
    rig.clock.advance(minutes=1)
    # Shown to the same pass after its report was kept, before the tick that settles it.
    (session,) = db.execute("SELECT session FROM runs WHERE handle = ?", (run.handle,)).fetchone()
    seen_late = rig.ctx.services.refs.remember(HandleKind.MESSAGE, MAIL, late)
    db.execute(
        "INSERT INTO mail_seen (source_id, locator, handle, received_at, first_seen_at, triaged, "
        "delivered_session) VALUES (?, ?, ?, ?, ?, 1, ?) ON CONFLICT (source_id, locator) DO "
        "UPDATE SET first_seen_at = excluded.first_seen_at, triaged = 1, "
        "delivered_session = excluded.delivered_session",
        (MAIL, late, seen_late, stamp(rig.clock), stamp(rig.clock), session),
    )
    db.commit()
    run_tick(rig.app)
    present = handled[:1] if case == "covered, partial result" else handled

    unread = {loc: rig.fake.mail.is_unread(MAIL, loc) for loc in [*present, late]}
    if covered:
        assert not any(unread[loc] for loc in present)
    else:
        assert all(unread[loc] for loc in handled), "mail stays unread without option and grant"
    stamped = {
        r["locator"]
        for r in db.execute("SELECT locator FROM mail_seen WHERE read_marked_at IS NOT NULL")
    }
    assert stamped == (set(present) if covered else set())
    assert unread[late], "mail that arrived after the report is never touched"
    waiting = repo.grants_in_states(db, (GrantState.PROPOSED,), MAIL)
    assert bool(waiting) is (case == "option on, no grant")


def test_report_read_work_survives_settlement_and_uses_only_that_passes_decisions(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    _enable_report_reads(rig)
    chat = rig.start()["data"]["session"]
    locators = {
        name: rig.fake.mail.add_message(MAIL, subject=name, internet_message_id=f"<test{i}@x>")
        for i, name in enumerate(("Before report", "Other session", "After report"))
    }
    set_schedule(rig.ctx, MORNING)
    rig.clock.advance(hours=2)
    run_tick(rig.app)
    [run] = runs_repo.recent_runs(rig.ctx.db, 1)
    started = rig.start(purpose="scheduled", scheduled_day=run.day)
    event = next(work for work in started["data"]["work"] if work["kind"] == "mail.new_unmatched")
    assert rig.call("find", **event["next"]["args"])["ok"]
    handles = {
        row["locator"]: row["handle"] for row in rig.rows("SELECT locator, handle FROM mail_seen")
    }

    def decision(name: str) -> list[dict[str, str]]:
        return [{"message": handles[locators[name]], "disposition": "handled"}]

    assert rig.call("next", handled=[event["event"]], mail_decisions=decision("Before report"))[
        "ok"
    ]
    assert rig.call("next", session=chat, mail_decisions=decision("Other session"))["ok"]
    session = started["data"]["session"]
    [other] = rig.rows(
        "SELECT delivered_session, decided_session FROM mail_seen WHERE locator = ?",
        locators["Other session"],
    )
    assert tuple(other) == (session, chat)
    assert rig.call(
        "keep", kind="artifact", owner=run.handle, reason="Morning report", text="One item."
    )["ok"]
    assert all(rig.fake.mail.is_unread(MAIL, loc) for loc in locators.values())

    def stop_after_settlement(*_: object) -> None:
        raise SystemExit("simulated interruption")

    with monkeypatch.context() as interrupted:
        interrupted.setattr(plan, "finish_report_reads", stop_after_settlement)
        with pytest.raises(SystemExit, match="simulated interruption"):
            plan.plan_runs(rig.ctx)
    finished = runs_repo.get_run(rig.ctx.db, run.handle)
    assert finished is not None
    assert finished.state is RunState.FINISHED
    assert all(rig.fake.mail.is_unread(MAIL, loc) for loc in locators.values())

    # Hold the resumed sweep until the later decision arrives at the exact report timestamp.
    with monkeypatch.context() as interrupted:
        interrupted.setattr(plan, "finish_report_reads", lambda _: None)
        assert rig.call("next", mail_decisions=decision("After report"))["ok"]
    run_tick(rig.app)
    assert {name for name, loc in locators.items() if not rig.fake.mail.is_unread(MAIL, loc)} == {
        "Before report"
    }
    assert rig.rows(
        "SELECT read_marked_at FROM mail_seen WHERE locator = ?", locators["Before report"]
    )[0][0]


def test_interrupted_report_read_dispatch_reconciles_the_original_operation(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    _enable_report_reads(rig)
    locator = rig.fake.mail.add_message(
        MAIL, subject="Read after report", internet_message_id="<receipt@x>"
    )
    set_schedule(rig.ctx, MORNING)
    rig.clock.advance(hours=2)
    run_tick(rig.app)
    [run] = runs_repo.recent_runs(rig.ctx.db, 1)
    started = rig.start(purpose="scheduled", scheduled_day=run.day)
    event = next(work for work in started["data"]["work"] if work["kind"] == "mail.new_unmatched")
    [hit] = rig.call("find", **event["next"]["args"])["data"]["hits"]
    assert rig.call(
        "next",
        handled=[event["event"]],
        mail_decisions=[{"message": hit["handle"], "disposition": "handled"}],
    )["ok"]
    assert rig.call(
        "keep", kind="artifact", owner=run.handle, reason="Morning report", text="One item."
    )["ok"]

    dispatch = rig.fake.mail.dispatch
    dispatched: list[str] = []

    def lose_ack(prepared: Prepared, key: str, attachments: Mapping[str, bytes]) -> DispatchResult:
        dispatched.append(key)
        dispatch(prepared, key, attachments)
        raise SystemExit("response lost")

    monkeypatch.setattr(rig.fake.mail, "dispatch", lose_ack)
    with pytest.raises(SystemExit, match="response lost"):
        plan.plan_runs(rig.ctx)
    [original] = rig.rows("SELECT handle, state FROM operations WHERE kind = 'mail.mark_read'")
    assert original["state"] == "dispatched"
    assert not rig.fake.mail.is_unread(MAIL, locator)
    assert rig.rows("SELECT read_marked_at FROM mail_seen WHERE locator = ?", locator)[0][0] is None

    # In particular, recovery cannot depend on the regular repeat-detection window.
    rig.clock.advance(hours=25)
    run_tick(rig.app)
    [reconciled] = rig.rows("SELECT handle, state FROM operations WHERE kind = 'mail.mark_read'")
    assert tuple(reconciled) == (original["handle"], "confirmed")
    assert rig.rows("SELECT read_marked_at FROM mail_seen WHERE locator = ?", locator)[0][0]
    run_tick(rig.app)
    assert len(dispatched) == 1
