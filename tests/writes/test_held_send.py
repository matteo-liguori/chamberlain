"""Held sends: a drafted reply waits for the owner, then goes once on confirmation (W-48, W-49)."""

from dataclasses import dataclass
from typing import Any

import pytest

from chamberlain.domain.grants import GrantState, Requirement
from chamberlain.domain.intents import IntentKind
from chamberlain.domain.operations import OperationState
from chamberlain.memory.cards import CardService
from chamberlain.safety.approvals import activate
from chamberlain.schema.errors import ChamberlainError, ErrorCode
from chamberlain.surface.viewer.app import ViewerApp
from chamberlain.writes import repo
from chamberlain.writes.held import ACTOR
from chamberlain.writes.models import GrantRow, OperationRow, Proposal
from chamberlain_dev.fakes import Fault
from support.write_rig import MAIL, WriteRig
from support.wsgi import ORIGIN, Response, call

TOKEN = "t" * 43


def confirm(rig: WriteRig, grant: str, content_sha256: str) -> Response:
    """The owner's click in the viewer: the real endpoint, with token and origin."""
    app = ViewerApp(lambda: rig.engine().ctx, token=TOKEN, origin=ORIGIN, policy=rig.policy)
    return call(
        app, TOKEN, "POST", f"/api/grants/{grant}/confirm", {"content_sha256": content_sha256}
    )


def owner_action(rig: WriteRig, title: str = "Approve the reply to Sophie: the dates") -> str:
    cards = CardService(rig.db, rig.clock)
    card = cards.create(title="Sophie")
    view = cards.add_action(
        card.handle, None, title=title, due_at=None, snooze_until=None, for_owner=True
    )
    return view.actions[0].handle


def action_row(rig: WriteRig, action: str) -> Any:
    return rig.db.execute("SELECT * FROM actions WHERE handle = ?", (action,)).fetchone()


@dataclass(frozen=True)
class Held:
    proposal: Proposal
    grant: GrantRow
    operation: OperationRow

    @property
    def ready(self) -> bool:
        return self.proposal.ready

    @property
    def content_sha256(self) -> str:
        return self.proposal.content_sha256


def held(rig: WriteRig, action: str, **kwargs: Any) -> Held:
    proposal = rig.engine().propose_intent(rig.send(**kwargs), hold_for=action)
    assert proposal.grant is not None
    assert proposal.operation is not None
    return Held(proposal, proposal.grant, proposal.operation)


def test_w48_a_held_send_waits_for_the_owner_even_under_a_standing_grant(rig: WriteRig) -> None:
    rig.standing_grant(("friend@example.org",))
    action = owner_action(rig)
    proposal = held(rig, action)
    assert not proposal.ready
    assert proposal.proposal.requirement is Requirement.HUMAN_CONFIRMATION
    grant = proposal.grant
    assert grant.action == action
    assert grant.state is GrantState.PROPOSED
    assert proposal.operation.card == action_row(rig, action)["card"]
    with pytest.raises(ChamberlainError):
        rig.engine().do(proposal.operation.handle)
    assert rig.sent_copies() == 0
    # Proposing the same text again, without the action, does not release it either.
    again = rig.engine().propose_intent(rig.send(), card=proposal.operation.card)
    assert not again.ready


def test_a_scheduled_agent_holds_a_one_off_reply_without_a_card(rig: WriteRig) -> None:
    from chamberlain.schema.base import ToolName
    from chamberlain.schema.tools import ProposeRequest, ProposeResponse
    from chamberlain.writes.handlers import make_handlers
    from support.write_rig import SESSION

    rig.db.execute(
        "INSERT OR REPLACE INTO sessions (handle, agent, purpose, started_at, last_seen_at) "
        "VALUES (?, 'codex', 'scheduled', '2026-01-05T06:00:00Z', '2026-01-05T06:00:00Z')",
        (SESSION,),
    )
    rig.standing_grant(("friend@example.org",))
    engine = rig.engine()
    intent = rig.send()
    ordinary = engine.propose_intent(intent)
    assert ordinary.ready

    tool = make_handlers()[ToolName.PROPOSE]
    result = tool(engine.ctx, ProposeRequest(intent=intent, hold_for_owner=True))
    data = result.data
    assert isinstance(data, ProposeResponse)
    assert data.grant is not None
    assert data.operation is not None
    assert data.owner_card == data.grant
    assert not data.ready
    assert not data.opened_in_viewer
    grant = engine.grants.get(data.grant)
    assert grant.is_held
    assert grant.card is None
    assert grant.action is None
    assert grant.state is GrantState.PROPOSED
    assert engine.get(data.operation).card is None
    assert not engine.propose_intent(intent).ready
    with pytest.raises(ChamberlainError):
        engine.do(data.operation)
    assert rig.db.execute("SELECT count(*) FROM cards").fetchone()[0] == 0
    assert rig.sent_copies() == 0


def test_w49_confirming_sends_the_exact_text_once_and_finishes_the_action(rig: WriteRig) -> None:
    action = owner_action(rig)
    proposal = held(rig, action, to=("stranger@example.org",), body="Exactly this.")
    reply = confirm(rig, proposal.grant.handle, proposal.content_sha256)
    assert reply.status == 200
    assert reply.body["send"]["result"] == "sent"
    assert reply.body["state"] == "spent"
    op = repo.get_operation(rig.db, proposal.operation.handle)
    assert op is not None
    assert op.state is OperationState.CONFIRMED
    assert op.intent_sha256 == proposal.content_sha256
    assert rig.sent_copies() == 1
    sent = [m for m in rig.fake.world.mail["mail:test"] if m.body == "Exactly this."]
    assert len(sent) == 1
    row = action_row(rig, action)
    assert row["state"] == "done"
    assert str(row["outcome"]).startswith("Sent as approved at ")
    assert str(row["outcome"]).endswith(" (local)")
    actors = {
        r["actor"]
        for r in rig.db.execute("SELECT actor FROM audit_log WHERE subject = ?", (op.handle,))
    }
    assert ACTOR in actors


def test_w49_a_second_confirm_and_a_later_do_never_send_twice(rig: WriteRig) -> None:
    action = owner_action(rig)
    proposal = held(rig, action)
    assert confirm(rig, proposal.grant.handle, proposal.content_sha256).status == 200
    second = confirm(rig, proposal.grant.handle, proposal.content_sha256)
    assert second.status == 409
    done = rig.engine().do(proposal.operation.handle)
    assert done.state is OperationState.CONFIRMED
    applied = [r for r in rig.fake.world.dispatch_log if r.applied]
    assert len(applied) == 1
    assert rig.sent_copies() == 1


def test_forgetting_a_held_draft_closes_the_owner_action_waiting_on_it(rig: WriteRig) -> None:
    action = owner_action(rig)
    proposal = held(rig, action)
    rig.ctx.services.writes.revoke_grant(proposal.grant.handle, actor="agent:x")
    assert action_row(rig, action)["state"] == "done"


@pytest.mark.parametrize("verb", ["decline", "revoke"])
def test_ending_a_held_draft_in_the_permissions_window_closes_its_action(
    rig: WriteRig, verb: str
) -> None:
    action = owner_action(rig)
    grant = held(rig, action).grant
    if verb == "revoke":  # confirmed, but the send has not gone
        activate(rig.ctx, grant.handle)
    app = ViewerApp(lambda: rig.engine().ctx, token=TOKEN, origin=ORIGIN, policy=rig.policy)
    assert call(app, TOKEN, "POST", f"/api/grants/{grant.handle}/{verb}", {}).status == 200
    assert action_row(rig, action)["state"] == "done"


def test_w49_a_send_that_fails_leaves_the_action_open_with_the_reason(rig: WriteRig) -> None:
    action = owner_action(rig)
    proposal = held(rig, action)
    rig.fake.arm(Fault.BUSY_BEFORE_APPLY)
    reply = confirm(rig, proposal.grant.handle, proposal.content_sha256)
    assert reply.body["send"]["result"] == "not_sent"
    row = action_row(rig, action)
    assert row["state"] == "open"
    notes = rig.db.execute("SELECT text FROM notes WHERE action = ?", (action,)).fetchall()
    assert any("was not sent" in str(n["text"]) for n in notes)
    assert rig.sent_copies() == 0


def test_w49_an_uncertain_send_is_left_for_reconcile_and_said_so(rig: WriteRig) -> None:
    action = owner_action(rig)
    proposal = held(rig, action)
    rig.fake.arm(Fault.LOSE_BEFORE_APPLY)
    reply = confirm(rig, proposal.grant.handle, proposal.content_sha256)
    assert reply.body["send"]["result"] == "uncertain"
    assert action_row(rig, action)["state"] == "open"
    notes = rig.db.execute("SELECT text FROM notes WHERE action = ?", (action,)).fetchall()
    assert any("never send it again" in str(n["text"]) for n in notes)


def test_w49_a_confirmed_one_off_send_without_an_action_still_goes(rig: WriteRig) -> None:
    proposal = rig.engine().propose_intent(rig.send(to=("stranger@example.org",)))
    assert proposal.grant is not None
    assert proposal.grant.action is None
    reply = confirm(rig, proposal.grant.handle, proposal.content_sha256)
    assert reply.body["send"]["result"] == "sent"
    assert rig.sent_copies() == 1


def test_w48_only_an_open_owner_action_can_hold_a_send(rig: WriteRig) -> None:
    cards = CardService(rig.db, rig.clock)
    card = cards.create(title="Elsewhere")
    plain = cards.add_action(card.handle, None, title="Mine", due_at=None, snooze_until=None)
    with pytest.raises(ChamberlainError) as raised:
        rig.engine().propose_intent(rig.send(), hold_for=plain.actions[0].handle)
    assert raised.value.code is ErrorCode.REQUEST_INVALID
    action = owner_action(rig)
    with pytest.raises(ChamberlainError):
        rig.engine().propose_intent(rig.send(), hold_for=action, card=card.handle)


def test_w49_the_confirmation_page_shows_everything_that_will_be_sent(rig: WriteRig) -> None:
    from chamberlain.safety.approvals import grant_detail

    original = rig.seed_message("<orig@example.org>")
    action = owner_action(rig)
    intent = rig.send(to=("a@example.org",), subject="Re: Dates", body="Line one.\nLine two.")
    intent = intent.model_copy(
        update={"cc": ("b@example.org",), "high_importance": True, "reply_to": original}
    )
    proposal = rig.engine().propose_intent(intent, hold_for=action)
    assert proposal.grant is not None
    shown = grant_detail(rig.engine().ctx, proposal.grant.handle)["rendered"]
    for part in (
        "Confirming sends this message at once",
        "To: a@example.org",
        "Cc: b@example.org",
        "Subject: Re: Dates",
        "Importance: high",
        f"In reply to: {original}",
        "Line one.\nLine two.",
    ):
        assert part in shown
    assert IntentKind.MAIL_SEND.value == "mail.send"


# --- the whole round trip in the fake world -------------------------------------------------

OTHER = "mail:paired"


def two_mailboxes(rig: WriteRig, *, exchange: bool, sent_copy: str) -> None:
    """The sender and a paired mailbox the owner controls, as the live test's cross pair."""
    rig.fake.mail.add_source(OTHER)
    rig.fake.mail.set_address(MAIL, "owner@example.org")
    rig.fake.mail.set_address(OTHER, "paired@example.org")
    rig.fake.mail.act_like_exchange(MAIL, exchange)
    rig.fake.mail.set_sent_copy(MAIL, sent_copy)
    rig.fake.world.owner_composers.append("the owner's own unsent reply")
    rig.fake.mail.add_message(
        MAIL, folder_id="f-drafts", internet_message_id="<owner-draft@example.org>"
    )


@pytest.mark.parametrize(("exchange", "sent_copy"), [(False, "client"), (True, "server")])
def test_d_approve_then_send_one_submission_one_arrival_one_sent_copy(
    rig: WriteRig, exchange: bool, sent_copy: str
) -> None:
    two_mailboxes(rig, exchange=exchange, sent_copy=sent_copy)
    action = owner_action(rig)
    proposal = held(rig, action, to=("paired@example.org",), body="Approved words.")
    reply = confirm(rig, proposal.grant.handle, proposal.content_sha256)
    assert reply.body["send"]["result"] == "sent"
    world = rig.fake.world
    assert len(world.submissions) == 1
    token = world.submissions[0].token
    assert rig.fake.mail.sent_copies(MAIL, token) == 1
    assert rig.fake.mail.copies(OTHER, token, "f-inbox") == 1
    assert world.open_composers == 0
    assert world.owner_composers == ["the owner's own unsent reply"]
    assert rig.fake.mail.copies(MAIL, "<owner-draft@example.org>", "f-drafts") == 1
    # Confirming again, or the agent's `do`, never submits a second time.
    confirm(rig, proposal.grant.handle, proposal.content_sha256)
    rig.engine().do(proposal.operation.handle)
    assert len(world.submissions) == 1


def test_c_a_client_copy_on_an_exchange_like_server_leaves_two_and_doctor_says_so(
    rig: WriteRig,
) -> None:
    from chamberlain.attention.sent_copies import sent_copy_checks

    two_mailboxes(rig, exchange=True, sent_copy="client")
    assert sent_copy_checks(rig.engine().ctx)[0].status == "ok"
    action = owner_action(rig)
    proposal = held(rig, action, to=("paired@example.org",))
    confirm(rig, proposal.grant.handle, proposal.content_sha256)
    token = rig.fake.world.submissions[0].token
    assert len(rig.fake.world.submissions) == 1
    assert rig.fake.mail.sent_copies(MAIL, token) == 2
    check = sent_copy_checks(rig.engine().ctx)[0]
    assert check.status == "warn"
    assert check.fix is not None
    assert "sent_copy: server" in check.fix


@pytest.mark.parametrize(("purpose", "opens"), [("interactive", True), ("scheduled", False)])
def test_w49_a_reply_proposed_in_a_chat_opens_the_viewer_on_it(
    rig: WriteRig, purpose: str, opens: bool
) -> None:
    from dataclasses import replace

    from chamberlain.app.context import TickSteps
    from chamberlain.schema.base import ToolName
    from chamberlain.schema.tools import ProposeRequest, ProposeResponse
    from chamberlain.writes.handlers import make_handlers
    from support.write_rig import SESSION

    rig.db.execute(
        "INSERT OR REPLACE INTO sessions (handle, agent, purpose, started_at, last_seen_at) "
        "VALUES (?, 'codex', ?, '2026-01-05T06:00:00Z', '2026-01-05T06:00:00Z')",
        (SESSION, purpose),
    )
    rig.db.commit()
    shown: list[tuple[str, str]] = []

    def show(_ctx: Any, agent: str, grant: str) -> bool:
        shown.append((agent, grant))
        return True

    ctx = replace(rig.engine().ctx, tick_steps=TickSteps(show_held=show))
    request = ProposeRequest(intent=rig.send(to=("stranger@example.org",)))
    result = make_handlers()[ToolName.PROPOSE](ctx, request)
    data = result.data
    assert isinstance(data, ProposeResponse)
    assert data.grant is not None
    assert data.opened_in_viewer is opens
    assert shown == ([("codex", data.grant)] if opens else [])
    assert rig.sent_copies() == 0, "nothing is sent before the click"


def test_the_live_test_confirms_only_its_own_marked_reply_to_the_owner(rig: WriteRig) -> None:
    from types import SimpleNamespace

    from chamberlain.domain.testmark import MARKER
    from chamberlain_dev.livetest.commands import own_test_grant
    from support.write_rig import OWNER

    rig.own(MAIL, OWNER)
    app: Any = SimpleNamespace(context=rig.engine().ctx)

    def grant_for(**kwargs: Any) -> str:
        proposal = held(rig, owner_action(rig, f"Approve {len(kwargs)} {kwargs}"[:60]), **kwargs)
        return proposal.grant.handle

    marked = f"{MARKER} 20260105T060000-abcd approved_send a-b"
    assert own_test_grant(app, grant_for(to=(OWNER,), subject=marked))
    assert not own_test_grant(app, grant_for(to=(OWNER,), subject="Real reply"))
    assert not own_test_grant(app, grant_for(to=("stranger@example.org",), subject=marked))


def test_a_send_shows_the_card_rules_and_the_permission_that_covers_it(rig: WriteRig) -> None:
    action = owner_action(rig)
    card = str(action_row(rig, action)["card"])
    cards = CardService(rig.db, rig.clock)
    cards.update(card, cards.view(card).version, {"rules": "Keep it to the dates."})
    grant = rig.standing_grant(("friend@example.org",))
    set_aside = held(rig, action).proposal
    assert set_aside.card_rules == "Keep it to the dates."
    assert set_aside.permission is not None
    assert grant.handle in set_aside.permission
    assert "still needs approval" in set_aside.permission
    uncovered = rig.engine().propose_intent(rig.send(to=("stranger@example.org",)))
    assert uncovered.card_rules is None
    assert uncovered.permission == "No standing permission covers this send."
