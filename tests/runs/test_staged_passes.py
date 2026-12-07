"""Staged scheduled passes: the plan made at dispatch, the queued prompts and `next` by stage."""

import re
from contextlib import closing
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import pytest

from chamberlain.app.context import Context, SourceRouter
from chamberlain.app.wiring import run_tick
from chamberlain.attention import repo as attention_repo
from chamberlain.attention.models import EventDraft
from chamberlain.attention.tuning import PRIORITY
from chamberlain.domain.capabilities import HealthState
from chamberlain.domain.events import EventKind
from chamberlain.domain.handles import HandleKind, new_handle, ref_handle
from chamberlain.ports.clock import ManualClock
from chamberlain.runs import dispatch_repo, repo
from chamberlain.runs.models import PassKind, RunRow, RunState
from chamberlain.runs.schedule import ScheduleSpec, set_schedule
from chamberlain.store.migrate import stamp
from chamberlain.surface.agent import dispatch
from chamberlain.surface.agent.codex import CodexAdapter, Thread
from chamberlain.surface.agent.days import DayChats
from chamberlain_dev.fakes import FakeProvider
from support.wired import Wired, call_json

MAIL = "mail:test"
DAY = "2026-01-05"


class Codex(CodexAdapter):
    def __init__(self) -> None:
        self.sent: list[str] = []

    def ensure_app(self) -> bool:
        return True

    def queue(self, thread_id: str, text: str) -> None:
        self.sent.append(text)

    def first_start(self, since: int) -> dict[str, str]:
        match = re.search(
            r'scheduled_day "([0-9-]+)" and scheduled_dispatch "([0-9a-f]{32})"', self.sent[since]
        )
        assert match is not None
        return {"purpose": "scheduled", "scheduled_day": match[1], "scheduled_dispatch": match[2]}


class Days(DayChats):
    def __init__(self, checkout: Path, adapter: Codex) -> None:
        super().__init__(checkout, adapter)

    def resolve(self, ctx: Context, day: date, zone: ZoneInfo) -> Thread | None:
        return Thread(
            "1b7a82c0-cbf9-415d-8421-c411b1f45100",
            ctx.data_root,
            ctx.data_root / "rollout.jsonl",
            ctx.clock.now(),
            "vscode",
            "Codex Desktop",
            None,
        )


class World:
    """A dispatching app with one healthy mail source and passes at 09:00 and 14:00."""

    def __init__(self, root: Path) -> None:
        clock = ManualClock(datetime(2026, 1, 5, 8, 58, tzinfo=UTC))
        fake = FakeProvider(clock)
        fake.mail.add_source(MAIL)
        self.codex = Codex()
        self.days = Days(root, self.codex)
        self.wired = Wired(
            root,
            clock=clock,
            sources=SourceRouter(mail={MAIL: fake.mail}),
            dispatch_passes=True,
        )
        self.app, self.clock = self.wired.app, clock
        now = stamp(self.clock)
        self.ctx.db.execute(
            "INSERT INTO sources (id, kind, connector, created_at, updated_at) "
            "VALUES (?, 'mail', 'fake', ?, ?)",
            (MAIL, now, now),
        )
        set_schedule(self.ctx, ScheduleSpec("first", PassKind.MAIL, "09:00", "UTC"))
        set_schedule(self.ctx, ScheduleSpec("second", PassKind.MAIL, "14:00", "UTC"))

    @property
    def ctx(self) -> Context:
        return self.app.context

    def at(self, hour: int, minute: int = 1) -> None:
        self.clock.set(datetime(2026, 1, 5, hour, minute, tzinfo=UTC))
        run_tick(self.app)

    def dispatch_run(self, schedule: str) -> str:
        run = repo.run_for_day(self.ctx.db, schedule, DAY)
        assert run is not None
        return run.handle

    def dispatch(self) -> dict[str, str] | None:
        return dispatch.tick(self.ctx, self.days)

    def seed(self, kind: str, count: int, subjects: list[str] | None = None) -> list[str]:
        """Open events of a kind, as the tick's detectors would have left them."""
        handles: list[str] = []
        for number in range(count):
            handle = new_handle(HandleKind.EVENT)
            draft = EventDraft(
                EventKind(kind),
                subjects[number] if subjects else new_handle(HandleKind.CARD),
                "Something to see to.",
                PRIORITY[EventKind(kind)],
            )
            attention_repo.insert_event(self.ctx.db, handle, draft, stamp(self.clock))
            handles.append(handle)
        return handles

    def open_cards(self, count: int) -> list[str]:
        now = stamp(self.clock)
        handles = [new_handle(HandleKind.CARD) for _ in range(count)]
        for number, handle in enumerate(handles):
            self.ctx.db.execute(
                "INSERT INTO cards (handle, title, created_at, updated_at) VALUES (?, ?, ?, ?)",
                (handle, f"Card {number}", now, now),
            )
        return handles

    def start(self, first_prompt: int) -> dict[str, Any]:
        reply = self.app.call("start", self.codex.first_start(first_prompt))
        assert reply.ok
        return reply.model_dump(mode="json", exclude_none=True)

    def next(self, **request: Any) -> dict[str, Any]:
        return call_json(self.app, "next", **request)

    def finish_first_pass(self) -> RunRow:
        """The 09:00 pass runs and keeps its report: it now owns today's daily report."""
        self.at(9)
        assert self.dispatch() is not None
        session = self.start(0)["data"]["session"]
        run = repo.run_for_day(self.ctx.db, "first", DAY)
        assert run is not None
        done = {"kind": "artifact", "owner": run.handle, "reason": "r", "text": "Done."}
        assert self.app.call("keep", {**done, "session": session}).ok
        self.clock.advance(minutes=1)
        run_tick(self.app)
        settled = repo.get_run(self.ctx.db, run.handle)
        assert settled is not None
        assert settled.state is RunState.FINISHED
        return settled


@pytest.fixture
def world(tmp_path: Path) -> Any:
    made = World(tmp_path)
    with closing(made.app):
        yield made


def test_the_first_pass_of_a_day_is_never_skipped_for_having_nothing_new(world: World) -> None:
    world.at(9)
    assert world.dispatch() == {"state": "queued", "run": world.dispatch_run("first")}
    assert len(world.codex.sent) == 1


def test_a_source_that_is_not_fine_is_never_a_reason_to_skip_a_pass(world: World) -> None:
    world.finish_first_pass()
    world.at(14)
    attention_repo.write_health(
        world.ctx.db, MAIL, HealthState.STALE, stamp(world.clock), stamp(world.clock)
    )
    sent = len(world.codex.sent)

    assert (world.dispatch() or {}).get("state") == "queued"
    assert len(world.codex.sent) == sent + 1


def test_a_pass_with_nothing_new_queues_nothing_and_ends_as_a_quiet_finished_run(
    world: World,
) -> None:
    first = world.finish_first_pass()
    world.at(14)
    sent = len(world.codex.sent)

    result = world.dispatch()

    assert result == {"state": "quiet", "run": world.dispatch_run("second")}
    assert len(world.codex.sent) == sent
    assert dispatch_repo.pending(world.ctx.db) is None
    quiet = repo.run_for_day(world.ctx.db, "second", DAY)
    assert quiet is not None
    assert (quiet.state, quiet.session, quiet.started_at) == (RunState.FINISHED, None, None)
    assert quiet.report_owner == first.handle
    assert repo.live_run(world.ctx.db) == repo.get_run(world.ctx.db, first.handle)


def test_a_small_pass_is_one_prompt_that_works_every_stage_in_order(world: World) -> None:
    world.at(9)
    world.seed("reminder.due", 2)
    world.seed("calendar.conflict", 1)

    assert (world.dispatch() or {}).get("state") == "queued"

    assert len(world.codex.sent) == 1
    prompt = world.codex.sent[0]
    assert "scheduled_dispatch" in prompt
    order = [
        prompt.index(f"Stage {n} of 3: {name}")
        for n, name in enumerate(("cards", "calendar", "report"), 1)
    ]
    assert order == sorted(order)
    assert "2 reminders due" in prompt


@pytest.fixture
def large(world: World) -> World:
    """Nine items in two stages: a pass too big for one turn."""
    world.at(9)
    cards = world.open_cards(6)
    world.ctx.db.execute(  # older over-cap cards, already checked: only their trim is due
        "UPDATE cards SET over_cap = 1, created_at = '2025-12-01T00:00:00Z', checked_at = ?",
        (stamp(world.clock),),
    )
    world.seed("card.review_due", 6, cards)
    world.seed("calendar.conflict", 3)
    assert (world.dispatch() or {}).get("state") == "queued"
    return world


def test_a_large_pass_queues_one_prompt_per_stage_in_order_and_only_the_first_starts(
    large: World,
) -> None:
    prompts = large.codex.sent
    assert len(prompts) == 3
    for number, (stage, found) in enumerate(
        (("cards", "6 card reviews"), ("calendar", "3 calendar conflicts"), ("report", "")),
        1,
    ):
        assert prompts[number - 1].find(f"Stage {number} of 3: {stage}") >= 0
        assert found in prompts[number - 1]
    assert "`start` with purpose" in prompts[0]
    token = large.codex.first_start(0)["scheduled_dispatch"]
    for later in prompts[1:]:
        assert "`start` with purpose" not in later
        assert "do not call `start` again" in later
        assert token in later


def test_next_by_stage_offers_only_that_stage_and_says_when_it_is_complete(large: World) -> None:
    started = large.start(0)
    session = started["data"]["session"]
    assert {w["kind"] for w in started["data"]["work"]} == {"card.review_due"}
    assert started["data"]["more_work"] == 2  # the sixth review and the card the rotation picked

    last = large.next(session=session, stage="cards", handled=_events(started["data"]))
    assert {w["kind"] for w in last["work"]} == {"card.review_due", "card.rotation_due"}
    assert last["stage_complete"] is False
    # Later stages find the session from the pass's own dispatch code.
    done = large.next(
        scheduled_dispatch=large.codex.first_start(0)["scheduled_dispatch"],
        stage="cards",
        handled=_events(last),
    )
    assert done["session"] == session
    assert done["stage_complete"] is True
    assert "End your turn now" in done["stage_note"]

    calendar = large.next(session=session, stage="calendar")
    assert {w["kind"] for w in calendar["work"]} == {"calendar.conflict"}


def test_items_left_undecided_are_asked_about_once_then_roll_into_the_report_stage(
    large: World,
) -> None:
    started = large.start(0)["data"]
    session = started["session"]
    left_over, *decided = _events(started)
    sixth = large.next(session=session, stage="cards", handled=decided)

    asked = large.next(session=session, stage="cards", handled=_events(sixth))
    assert _events(asked) == [left_over]
    assert asked["stage_complete"] is False

    rolled = large.next(session=session, stage="cards")
    assert rolled["stage_complete"] is True
    assert "report stage" in rolled["stage_note"]
    assert left_over not in _events(large.next(session=session, stage="calendar"))
    assert left_over in _events(large.next(session=session, stage="report"))


def test_the_report_stage_asks_once_for_a_report_that_was_not_kept(large: World) -> None:
    session = large.start(0)["data"]["session"]
    run = large.dispatch_run("first")
    for stage in ("cards", "calendar"):
        while not large.next(session=session, stage=stage)["stage_complete"]:
            pass
    notes: list[str] = []
    reply = large.next(session=session, stage="report")
    while not reply["stage_complete"]:
        notes.append(reply.get("stage_note", ""))
        reply = large.next(session=session, stage="report", handled=_events(reply))
    assert sum(f"owner: {run}" in note for note in notes) == 1  # asked once, naming the run
    assert "No report was kept" in reply["stage_note"]


def test_a_later_stage_item_is_not_shown_early_as_a_notice_and_still_reaches_its_stage(
    large: World,
) -> None:
    session = large.start(0)["data"]["session"]
    large.seed("operation.uncertain", 1)

    other_call = large.app.call("find", {"session": session, "scope": "cards"})

    assert other_call.notices == ()
    calendar = large.next(session=session, stage="calendar")
    assert "operation.uncertain" in {w["kind"] for w in calendar["work"]}


def _events(data: dict[str, Any]) -> list[str]:
    return [w["event"] for w in data["work"]]


def test_card_rotation_and_leftover_labels_never_wake_an_agent_for_a_quiet_pass(
    world: World,
) -> None:
    world.finish_first_pass()
    world.at(14)
    world.open_cards(30)  # a rotation is due ...
    world.seed("calendar.label_needed", 1)  # ... and a label item was left over
    sent = len(world.codex.sent)

    assert (world.dispatch() or {}).get("state") == "quiet"
    assert len(world.codex.sent) == sent


def test_upkeep_joins_a_pass_that_runs_without_making_it_several_turns(world: World) -> None:
    world.finish_first_pass()
    world.at(14)
    world.open_cards(30)
    world.seed("reminder.due", 1)
    sent = len(world.codex.sent)

    assert (world.dispatch() or {}).get("state") == "queued"

    [prompt] = world.codex.sent[sent:]  # the rotation does not make this a large pass
    assert "Stage 1 of 3: cards. Found: 4 cards to look over, 1 reminder due." in prompt
    assert "Stage 2 of 3: calendar. Found: events this week to check for a category" in prompt


def test_the_digest_comes_once_at_the_report_stage_from_what_the_session_wrote(
    large: World,
) -> None:
    started = large.start(0)["data"]
    session = started["session"]
    db = large.ctx.db
    now = stamp(large.clock)
    for number, disposition in enumerate(("linked", "handled", "dismissed")):
        db.execute(
            "INSERT INTO mail_seen (source_id, locator, handle, received_at, first_seen_at, "
            "message_key, triaged, disposition, decided_session) "
            "VALUES (?, ?, ?, ?, ?, ?, 1, ?, ?)",
            (
                MAIL,
                f"loc{number}",
                ref_handle(HandleKind.MESSAGE, MAIL, f"loc{number}"),
                now,
                now,
                f"k{number}",
                disposition,
                session,
            ),
        )
    made = large.app.call("card", {"op": "create", "session": session, "fields": {"title": "New"}})
    assert made.ok, made.error
    [kept] = large.open_cards(1)
    db.execute(
        "UPDATE cards SET created_at = '2025-12-01T00:00:00Z', updated_at = created_at "
        "WHERE handle = ?",
        (kept,),
    )
    assert large.app.call(
        "card", {"op": "check", "card": kept, "outcome": "Still live.", "session": session}
    ).ok
    db.execute(
        "INSERT INTO event_labels (identity, category, last_day, labelled_at) "
        "VALUES (?, 'work', ?, ?)",
        ("a" * 64, DAY, now),
    )

    first = large.next(session=session, stage="report")
    digest = first["digest"]
    assert len(digest) <= 1_800
    for expected in (
        "Mail: 3 decided",
        "Cards created: 1",
        "checked and kept as they were: 1",
        "Still live.",
        "Calendar categories set: 1 (work 1)",
        "Left undecided: 5",
    ):
        assert expected in digest
    assert "digest" not in large.next(session=session, stage="report")


def test_a_later_mail_part_offers_the_mail_shown_but_left_undecided_and_cannot_complete_early(
    world: World,
) -> None:
    db = world.ctx.db
    now = stamp(world.clock)
    for number in range(20):
        db.execute(
            "INSERT INTO mail_seen (source_id, locator, handle, received_at, first_seen_at, "
            "message_key) VALUES (?, ?, ?, ?, ?, ?)",
            (
                MAIL,
                f"loc{number}",
                ref_handle(HandleKind.MESSAGE, MAIL, f"loc{number}"),
                f"2026-01-05T08:{number:02d}:00Z",
                now,
                f"k{number}",
            ),
        )
    world.at(9)
    assert (world.dispatch() or {}).get("state") == "queued"
    started = world.start(0)["data"]
    session = started["session"]
    [batch] = [w["event"] for w in started["work"] if w["kind"] == "mail.new_unmatched"]
    # The agent decides the 15 of this part and acknowledges the batch, as it did on 3 Dec.
    for seq in range(1, 16):
        attention_repo.save_mail_decision(db, seq, "handled", stamp(world.clock), session)
    first = world.next(session=session, stage="mail", handled=[batch])
    assert first["stage_complete"] is True

    second = world.next(session=session, stage="mail")

    assert [w["kind"] for w in second["work"]] == ["mail.new_unmatched"]
    assert second["stage_complete"] is False
    assert "5 message(s) shown to you still have no decision" in second["stage_note"]
    assert world.next(session=session, stage="mail")["stage_complete"] is False  # the re-ask
    for seq in range(16, 21):
        attention_repo.save_mail_decision(db, seq, "handled", stamp(world.clock), session)
    assert world.next(session=session, stage="mail")["stage_complete"] is True
