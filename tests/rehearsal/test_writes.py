"""Prove rehearsal operation paths with write and reconcile ports that fail on contact."""

from collections.abc import Iterator
from dataclasses import replace

import pytest

from chamberlain.domain.calendar import Response
from chamberlain.domain.grants import GrantState, Requirement
from chamberlain.domain.handles import HandleKind
from chamberlain.domain.intents import (
    CalendarDelete,
    CalendarRespond,
    CalendarUpdate,
    IntentKind,
    MailDraftDiscard,
    MailDraftSave,
    MailDraftUpdate,
    MailMarkRead,
    MailMove,
    MailTrash,
    OutsideAction,
    OutsideCategory,
    WriteIntent,
)
from chamberlain.domain.operations import OperationState, ReconcileStatus
from chamberlain.memory.cards import CardService
from chamberlain.schema.errors import ChamberlainError, ErrorCode
from chamberlain.writes import rehearsal
from chamberlain.writes.confirm import confirm_grant
from chamberlain.writes.core import LEASE_SECONDS, Engine
from chamberlain.writes.held import send_approved
from support.write_rig import CALENDAR, MAIL, SimulatedCrash, WriteRig, make_rig


@pytest.fixture
def rig() -> Iterator[WriteRig]:
    made = make_rig()
    try:
        yield made
    finally:
        made.close()


def enable_rehearsal(rig: WriteRig, monkeypatch: pytest.MonkeyPatch) -> None:
    def forbidden(*args: object) -> None:
        pytest.fail("Rehearsal called a connector dispatch or reconcile port.")

    rig.ctx = replace(rig.ctx, rehearsal=True)
    for port in (rig.mail, rig.calendar):
        monkeypatch.setattr(port, "dispatch", forbidden)
        monkeypatch.setattr(port, "reconcile", forbidden)


def connector_intents(rig: WriteRig) -> tuple[WriteIntent, ...]:
    batch = (rig.seed_message(), rig.seed_message("<seed2@example.org>"))
    engine = rig.engine()
    saved = rig.agent_approves(
        engine.propose_intent(MailDraftSave(source=MAIL, subject="Fixture draft", body="Draft"))
    )
    assert saved.operation is not None
    draft = engine.view(engine.do(saved.operation.handle)).result_ref
    assert draft is not None
    raw = rig.mail.read(MAIL, rig.refs.locate(draft)[1]).raw_sha256
    assert raw is not None
    create = rig.event()
    stored = rig.fake.calendar.add_event(CALENDAR, create.event)
    event = rig.refs.remember(HandleKind.CALENDAR_EVENT, CALENDAR, stored)
    etag = rig.fake.calendar.read(CALENDAR, stored).etag
    invitation = rig.fake.calendar.add_event(
        CALENDAR,
        create.event,
        organiser="organiser@example.org",
        my_response=Response.NEEDS_ACTION,
    )
    invitation_ref = rig.refs.remember(HandleKind.CALENDAR_EVENT, CALENDAR, invitation)
    return (
        rig.send(),
        MailDraftSave(source=MAIL, subject="New draft", body="Private draft body"),
        MailDraftUpdate(
            source=MAIL, draft=draft, expected_sha256=raw, subject="Change draft", body="Change"
        ),
        MailDraftDiscard(source=MAIL, draft=draft, expected_sha256=raw),
        MailMove(source=MAIL, messages=batch, to_folder="f-archive", mark_read=True),
        MailTrash(source=MAIL, messages=batch),
        MailMarkRead(source=MAIL, messages=batch),
        create,
        CalendarUpdate(source=CALENDAR, event_ref=event, expected_etag=etag, event=create.event),
        CalendarDelete(source=CALENDAR, event_ref=event, expected_etag=etag),
        CalendarRespond(
            source=CALENDAR,
            event_ref=invitation_ref,
            expected_etag=rig.fake.calendar.read(CALENDAR, invitation).etag,
            response="accepted",
        ),
    )


def test_every_connector_write_is_simulated_once(
    rig: WriteRig, monkeypatch: pytest.MonkeyPatch
) -> None:
    intents = connector_intents(rig)
    assert {intent.kind for intent in intents} == set(IntentKind) - {IntentKind.OUTSIDE_ACTION}
    initial_writes = list(rig.fake.dispatch_log)
    enable_rehearsal(rig, monkeypatch)
    engine = rig.engine()
    for intent in intents:
        proposal = engine.propose_intent(intent)
        assert proposal.operation is not None
        assert not proposal.ready
        handle = proposal.operation.handle
        with pytest.raises(ChamberlainError):
            engine.do(handle)
        if proposal.requirement is Requirement.HUMAN_CONFIRMATION:
            rig.human_approves(proposal)
        else:
            assert rig.agent_approves(proposal).ready
        done = engine.do(handle)
        assert done.state is OperationState.CONFIRMED
        assert done.client_verified
        assert not done.server_verified
        assert rig.grant_for(done).state is GrantState.SPENT
        receipt = done.receipt()
        assert receipt is not None
        assert receipt.warnings == ("rehearsal",)
        if isinstance(intent, MailMove | MailTrash | MailMarkRead):
            assert [(item.locator, item.ok) for item in receipt.items] == [
                (rig.refs.locate(ref)[1], True) for ref in intent.messages
            ]
            assert all(
                rig.mail.folder_of(MAIL, item.locator) == "f-inbox" for item in receipt.items
            )
        if intent.kind in (IntentKind.MAIL_DRAFT_SAVE, IntentKind.CALENDAR_CREATE):
            assert receipt.result_ref is not None
            assert rig.refs.locate(receipt.result_ref) == (intent.source, f"rehearsal:{handle}")
        assert engine.do(handle).receipt_json == done.receipt_json

    rows = rehearsal.list_intents(rig.db)
    assert [row["kind"] for row in rows] == [intent.kind.value for intent in intents]
    assert rows[0]["recipients"] == ["friend@example.org"]
    assert rows[4]["count"] == 2
    assert rows[4]["summary"] == "Would file 2 messages in f-archive and mark them read"
    assert all("Private draft body" not in row["summary"] for row in rows)
    assert rig.fake.dispatch_log == initial_writes


def test_reconcile_uses_simulated_receipts_only(
    rig: WriteRig, monkeypatch: pytest.MonkeyPatch
) -> None:
    inherited = rig.ready_send(subject="Already in progress")
    rig.mail.crash_before_dispatch = True
    with pytest.raises(SimulatedCrash):
        rig.engine().do(inherited.handle)
    enable_rehearsal(rig, monkeypatch)

    def crash_after_record(*args: object) -> None:
        raise SimulatedCrash

    fresh = rig.ready_send(subject="Simulated")
    with monkeypatch.context() as inside:
        inside.setattr(Engine, "_settle_dispatch", crash_after_record)
        with pytest.raises(SimulatedCrash):
            rig.engine().do(fresh.handle)
    rig.clock.advance(seconds=LEASE_SECONDS + 1)
    engine = rig.engine(worker="restarted")
    done, changed = engine.reconcile(fresh.handle)
    assert changed
    assert done.state is OperationState.CONFIRMED
    assert rehearsal.reconcile(rig.db, fresh.handle).status is ReconcileStatus.PRESENT
    unknown, changed = engine.reconcile(inherited.handle)
    assert not changed
    assert unknown.state is OperationState.UNCERTAIN
    assert rehearsal.reconcile(rig.db, inherited.handle).status is ReconcileStatus.UNKNOWN
    assert [row["operation"] for row in rehearsal.list_intents(rig.db)] == [fresh.handle]


def test_held_reply_waits_then_simulates_after_confirmation(
    rig: WriteRig, monkeypatch: pytest.MonkeyPatch
) -> None:
    enable_rehearsal(rig, monkeypatch)
    cards = CardService(rig.db, rig.clock)
    card = cards.create(title="Mail")
    view = cards.add_action(
        card.handle, None, title="Approve reply", due_at=None, snooze_until=None, for_owner=True
    )
    action = view.actions[0].handle
    proposal = rig.engine().propose_intent(rig.send(), hold_for=action)
    assert proposal.operation is not None
    assert proposal.grant is not None
    assert proposal.grant.action == action
    assert proposal.grant.state is GrantState.PROPOSED
    with pytest.raises(ChamberlainError):
        rig.engine().do(proposal.operation.handle)
    assert rehearsal.list_intents(rig.db) == []
    ctx = rig.engine().ctx
    grant = confirm_grant(ctx, proposal.grant.handle, {"content_sha256": proposal.content_sha256})
    sent = send_approved(ctx, grant)
    assert sent is not None
    assert sent.message.startswith("Rehearsal recorded the approved send")
    assert send_approved(ctx, grant) is None
    assert [row["operation"] for row in rehearsal.list_intents(rig.db)] == [
        proposal.operation.handle
    ]
    assert rig.sent_copies() == 0


def test_rehearsal_will_not_tell_the_agent_to_act_outside(
    rig: WriteRig, monkeypatch: pytest.MonkeyPatch
) -> None:
    intent = OutsideAction(
        where="Council portal",
        what="Fill in the bins form",
        category=OutsideCategory.FORM_FILL,
        enters_password=False,
        pays=False,
        accepts_terms=False,
    )
    proposal = rig.agent_approves(rig.engine().propose_intent(intent))
    assert proposal.operation is not None
    assert proposal.ready
    enable_rehearsal(rig, monkeypatch)
    engine = rig.engine()
    with pytest.raises(ChamberlainError) as raised:
        engine.propose_intent(intent)
    assert raised.value.code is ErrorCode.CAPABILITY_UNSUPPORTED
    with pytest.raises(ChamberlainError) as raised:
        engine.do(proposal.operation.handle)
    assert raised.value.code is ErrorCode.CAPABILITY_UNSUPPORTED
    assert engine.get(proposal.operation.handle).state is OperationState.PROPOSED
    assert rehearsal.list_intents(rig.db) == []
