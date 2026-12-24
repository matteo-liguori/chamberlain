"""One standing permission for several sources of one kind (05-grants G-26)."""

import pytest
from pydantic import ValidationError

from chamberlain.domain.canonical import content_hash
from chamberlain.domain.grants import GrantState, StandingScope
from chamberlain.domain.intents import CalendarCreate, IntentKind
from chamberlain.safety.approvals import grant_detail, list_grants
from support.write_rig import CALENDAR, CALENDAR_B, MAIL, WriteRig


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
