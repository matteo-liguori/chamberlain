"""Outside actions and several sources in one standing grant (04-writes W-44 to W-47, 05-grants
G-25, G-26): one permission system, nothing verified that the harness did not do itself."""

import pytest
from pydantic import ValidationError

from chamberlain.domain.canonical import content_hash
from chamberlain.domain.grants import GrantState, Requirement, StandingScope
from chamberlain.domain.intents import CalendarCreate, IntentKind, OutsideAction, OutsideCategory
from chamberlain.domain.operations import OperationState
from chamberlain.runs.facts import change_lines
from chamberlain.safety.approvals import grant_detail, list_grants
from chamberlain.schema.errors import ChamberlainError, ErrorCode
from chamberlain.store.migrate import stamp
from chamberlain.surface.viewer import pages
from chamberlain.writes import repo
from chamberlain.writes.maintenance import maintain
from support.write_rig import CALENDAR, CALENDAR_B, MAIL, WriteRig

CARD = "card_0123456789abcdef"
FORM = OutsideCategory.FORM_FILL


def outside(**more: object) -> OutsideAction:
    fields: dict[str, object] = {
        "where": "Council portal",
        "what": "Fill in the bin collection form",
        "enters": "The owner's address",
        "category": FORM,
        "enters_password": False,
        "pays": False,
        "accepts_terms": False,
    }
    return OutsideAction.model_validate({**fields, **more})


def open_card(rig: WriteRig, handle: str = CARD) -> None:
    stored = stamp(rig.clock)
    rig.db.execute(
        "INSERT INTO cards (handle, title, state, created_at, updated_at) "
        "VALUES (?, 'Bins', 'open', ?, ?)",
        (handle, stored, stored),
    )


def standing_outside(rig: WriteRig, **more: object) -> str:
    """The agent asks for a standing permission; the owner clicks once."""
    fields: dict[str, object] = {
        "source": "outside:owner",
        "intent_kinds": frozenset({IntentKind.OUTSIDE_ACTION}),
        "title": "Council forms",
        "summary": "Fill in and send forms on the council portal for the bins card.",
        "where": "council portal",
        "categories": frozenset({FORM, OutsideCategory.FORM_SUBMIT}),
        "card": CARD,
    }
    scope = StandingScope.model_validate({**fields, **more})
    proposal = rig.engine().propose_standing(scope, card=scope.card)
    assert proposal.requirement is Requirement.HUMAN_CONFIRMATION
    assert proposal.grant is not None
    rig.human_approves(proposal)
    return proposal.grant.handle


def pass_changes(rig: WriteRig) -> str:
    return " ".join(change_lines(rig.ctx, "2026-01-05T08:00:00Z", stamp(rig.ctx.clock)))


def test_one_outside_action_by_the_owners_click_is_recorded_never_verified(rig: WriteRig) -> None:
    eng = rig.engine()
    proposal = eng.propose_intent(outside())
    assert proposal.requirement is Requirement.HUMAN_CONFIRMATION
    assert not proposal.ready
    assert "cannot check it" in proposal.preview
    ready = rig.approve(proposal)
    assert ready.ready
    assert ready.operation is not None
    handle = ready.operation.handle

    with pytest.raises(ChamberlainError):  # permission is taken before acting, not after
        eng.do(handle, "Done, reference 123")
    allowed = eng.do(handle)
    assert allowed.state is OperationState.AUTHORISED
    assert eng.do(handle).state is OperationState.AUTHORISED  # asking again changes nothing

    reported = eng.do(handle, "Submitted. Confirmation number BIN-42.")
    assert reported.state is OperationState.AGENT_REPORTED
    assert not (reported.client_verified)
    assert not (reported.server_verified)
    assert eng.do(handle).state is OperationState.AGENT_REPORTED  # a settled one answers the same
    shown = eng.view(reported)
    assert shown.state is OperationState.AGENT_REPORTED
    assert rig.grant_for(reported).state is GrantState.SPENT  # the one-off is used up
    assert rig.mail.reconcile_calls == 0, "no connector was asked anything"
    with pytest.raises(ChamberlainError):  # a report belongs to outside actions only
        eng.do(rig.ready_send().handle, "I sent it")

    text = pass_changes(rig)
    assert "Council portal" in text
    assert "reported by the assistant" in text
    assert "every change was verified" not in text, "the report never claims it checked this"

    # Allowed but never reported: closed after a day, and the report says so.
    second = eng.propose_intent(outside(what="Download the bin calendar", category="download"))
    approved = rig.approve(second)
    assert approved.operation is not None
    eng.do(approved.operation.handle)
    rig.clock.advance(hours=25)
    maintain(rig.ctx, rig.policy)
    assert rig.state(approved.operation.handle) == "abandoned"
    assert "never reported" in pass_changes(rig)


def test_form_password_payment_or_terms_are_refused_whatever_is_granted(rig: WriteRig) -> None:
    open_card(rig)
    standing_outside(rig)
    for flag in ("enters_password", "pays", "accepts_terms"):
        with pytest.raises(ChamberlainError) as refused:
            rig.engine().propose_intent(outside(**{flag: True}), card=CARD)
        assert refused.value.code is ErrorCode.REQUEST_INVALID
        assert "themselves" in (refused.value.fix or "")
    refusals = rig.db.execute(
        "SELECT COUNT(*) FROM audit_log WHERE kind = 'outside.refused'"
    ).fetchone()[0]
    assert refusals == 3, "each refusal is written down"
    assert (
        rig.db.execute("SELECT COUNT(*) FROM operations WHERE kind = 'outside.action'").fetchone()[
            0
        ]
        == 0
    ), "nothing was stored for it"
    with pytest.raises(ValidationError):  # the three flags must always be stated
        OutsideAction.model_validate(
            {"where": "x", "what": "y", "category": "other", "enters_password": False}
        )


def test_portal_credential_requires_a_matching_standing_grant(rig: WriteRig) -> None:
    open_card(rig)
    other = "card_fedcba9876543210"
    open_card(rig, other)
    engine = rig.engine()
    intent = outside(
        category="portal_read",
        what="Sign in to read a document",
        enters="Saved date of birth",
        enters_password=True,
    )
    standing_outside(rig)
    with pytest.raises(ChamberlainError, match="matching standing permission"):
        engine.propose_intent(intent, card=CARD)

    grant = standing_outside(rig, categories={OutsideCategory.PORTAL_READ})
    for request, card in (
        (intent, other),
        (intent.model_copy(update={"where": "Other portal"}), CARD),
    ):
        with pytest.raises(ChamberlainError, match="matching standing permission"):
            engine.propose_intent(request, card=card)
    proposal = engine.propose_intent(intent, card=CARD)
    assert proposal.ready
    assert proposal.operation is not None
    assert "Uses a sign-in credential" in proposal.preview
    assert engine.do(proposal.operation.handle).grant == grant


def test_a_standing_outside_permission_is_one_click_one_card_and_ends_with_the_card(
    rig: WriteRig,
) -> None:
    open_card(rig)
    other = "card_fedcba9876543210"
    open_card(rig, other)
    with pytest.raises(ChamberlainError):  # a card that does not exist cannot end it
        rig.engine().propose_standing(
            StandingScope(
                source="outside:owner",
                intent_kinds=frozenset({IntentKind.OUTSIDE_ACTION}),
                title="x",
                summary="y",
                where="z",
                categories=frozenset({FORM}),
                card="card_00000000000000aa",
            )
        )
    with pytest.raises(ChamberlainError):
        rig.engine().propose_intent(outside(), card="card_00000000000000aa")
    grant = standing_outside(rig, max_per_day=2)

    ready = rig.engine().propose_intent(outside(), card=CARD)
    assert ready.ready, "the click covers this kind of action on this card, where it is named"
    assert ready.operation is not None
    rig.engine().do(ready.operation.handle)
    rig.engine().do(ready.operation.handle, "Sent. Reference BIN-7.")
    assert state_of_grant(rig, grant) is GrantState.ACTIVE, "a pattern is not used up"
    again = rig.engine().propose_intent(outside(what="Fill in a second form"), card=CARD)
    assert again.ready
    assert again.operation is not None
    rig.engine().do(again.operation.handle)
    third = outside(what="Fill in a third form")
    assert not rig.engine().propose_intent(third, card=CARD).ready, "two a day, as the click said"
    rig.clock.advance(hours=25)
    assert rig.engine().propose_intent(third, card=CARD).ready, "a new day"

    # Nothing else is covered: another card, another place, another kind, no card at all.
    for intent, card in (
        (outside(), other),
        (outside(where="Bank"), CARD),
        (outside(category="download"), CARD),
        (outside(), None),
    ):
        assert not rig.engine().propose_intent(intent, card=card).ready, (intent, card)

    # The owner sees the pattern in plain words, each use, and it all shows on the card's timeline.
    detail = grant_detail(rig.ctx, grant)
    assert "The card it is bound to: Bins" in detail["rendered"]
    assert "council portal" in detail["rendered"]
    reported = [use for use in detail["uses"] if use["reported"]]
    assert len(reported) == 1
    assert reported[0]["state"].startswith("done, as reported")
    assert "BIN-7" in reported[0]["reported"]
    assert len(detail["uses"]) == 2, "the second one was allowed and not yet reported"
    items = [
        item
        for day in pages.timeline(rig.ctx, "UTC", None, 14)["days"]
        for item in day["items"]
        if item["kind"] == "outside"
    ]
    assert items
    assert all(item["card"] == "Bins" for item in items)
    assert "BIN-7" in text_of(items)
    assert "Council portal" in pass_changes(rig)

    rig.db.execute("UPDATE cards SET state = 'closed' WHERE handle = ?", (CARD,))
    with pytest.raises(ChamberlainError):  # a closed card cannot start anything new
        rig.engine().propose_intent(outside(), card=CARD)
    maintain(rig.ctx, rig.policy)
    assert state_of_grant(rig, grant) is GrantState.REVOKED


def test_a_standing_outside_permission_without_a_card_covers_any_matter_and_each_category_alone(
    rig: WriteRig,
) -> None:
    open_card(rig)
    standing_outside(rig, card=None, categories=frozenset({OutsideCategory.PORTAL_READ, FORM}))
    assert rig.engine().propose_intent(outside(category="portal_read")).ready
    assert rig.engine().propose_intent(outside(category="portal_read"), card=CARD).ready
    for category in ("form_submit", "form_submit_confirmed"):
        assert not rig.engine().propose_intent(outside(category=category), card=CARD).ready
    confirmed = frozenset({OutsideCategory.FORM_SUBMIT_CONFIRMED})
    standing_outside(rig, card=None, categories=confirmed)
    submit = outside(category="form_submit_confirmed", what="Send the form")
    assert not rig.engine().propose_intent(submit).ready, "each one waits for the owner (D1)"


def state_of_grant(rig: WriteRig, handle: str) -> GrantState:
    found = repo.get_grant(rig.db, handle)
    assert found is not None
    return found.state


def text_of(items: list[dict[str, str]]) -> str:
    return " ".join(f"{i['title']} {i['detail']}" for i in items)


def test_one_standing_permission_covers_each_of_several_calendars_and_nothing_else(
    rig: WriteRig,
) -> None:
    scope = StandingScope(
        source=CALENDAR_B,
        sources=frozenset({CALENDAR, CALENDAR_B}),
        intent_kinds=frozenset({IntentKind.CALENDAR_CREATE}),
        title="Add appointments I committed to",
        recipients=frozenset({"guest@example.org"}),
    )
    assert scope.source == CALENDAR, "the same set always gives the same scope"
    assert content_hash(scope) == content_hash(
        StandingScope(
            source=CALENDAR,
            sources=frozenset({CALENDAR_B, CALENDAR}),
            intent_kinds=frozenset({IntentKind.CALENDAR_CREATE}),
            title="Add appointments I committed to",
            recipients=frozenset({"guest@example.org"}),
        )
    )
    with pytest.raises(ValidationError):  # one role only
        StandingScope(
            source=CALENDAR,
            sources=frozenset({CALENDAR, MAIL}),
            intent_kinds=frozenset({IntentKind.CALENDAR_CREATE}),
            title="x",
        )

    proposal = rig.engine().propose_standing(scope)
    assert proposal.grant is not None
    rig.human_approves(proposal)  # one click for both
    live = list_grants(rig.ctx, ["active"])
    assert len(live) == 1
    assert live[0]["sources"] == [CALENDAR, CALENDAR_B]
    assert "calendar:two" in grant_detail(rig.ctx, proposal.grant.handle)["rendered"]

    base: CalendarCreate = rig.event(attendees=("guest@example.org",))
    for source in (CALENDAR, CALENDAR_B):
        ready = rig.engine().propose_intent(base.model_copy(update={"source": source}))
        assert ready.ready
        assert ready.grant is not None
        assert ready.grant.handle == proposal.grant.handle, source
    stranger = base.event.model_copy(update={"attendees": ("other@example.org",)})
    other = rig.engine().propose_intent(base.model_copy(update={"event": stranger}))
    assert not other.ready, "a guest the click did not name is not covered"
    withdrawn = rig.engine().grants.revoke(proposal.grant.handle, actor="human:viewer")
    assert withdrawn.state is GrantState.REVOKED
    for source in (CALENDAR, CALENDAR_B):
        gone = rig.engine().propose_intent(
            base.model_copy(
                update={
                    "source": source,
                    "event": base.event.model_copy(update={"title": "Another"}),
                }
            )
        )
        assert not gone.ready, "revoking ends it for every calendar it named"
