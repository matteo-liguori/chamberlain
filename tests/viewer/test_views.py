"""What the viewer shows besides the report: what waits on the owner, and unsettled writes."""

from typing import Any

from viewer_rig import Rig

from chamberlain.domain.grants import StandingScope
from chamberlain.domain.intents import IntentKind


def get(rig: Rig, path: str) -> dict[str, Any]:
    reply = rig.call("GET", path)
    assert reply.status == 200, reply.body
    return reply.body


def test_a_proposed_permission_waits_on_the_front_page_until_answered(rig: Rig) -> None:
    """Needs you is only on the front page: a permission that is not a held draft must be there."""
    proposed = rig.engine().propose_standing(
        StandingScope(
            source="mail:test",
            intent_kinds=frozenset({IntentKind.MAIL_SEND}),
            title="Send to a friend",
            recipients=frozenset({"b@example.org"}),
            max_per_day=3,
        )
    )
    handle = proposed.grant.handle  # type: ignore[union-attr]
    waiting = get(rig, "/api/report")["to_confirm"]
    assert waiting == [{"handle": handle, "title": "Send to a friend"}]
    rig.call("POST", f"/api/grants/{handle}/decline", {})
    assert get(rig, "/api/report")["to_confirm"] == []


def test_w41_uncertain_history_is_read_only_and_outside_needs_you(rig: Rig) -> None:
    proposal = rig.proposal(subject="Did this go out?")
    operation = proposal.operation.handle  # type: ignore[union-attr]
    rig.ctx.db.execute(
        "UPDATE operations SET state = 'uncertain', dispatched_at = ? WHERE handle = ?",
        ("2026-01-05T08:59:00Z", operation),
    )
    shown = get(rig, "/api/uncertain")["operations"]
    assert [o["handle"] for o in shown] == [operation]
    assert shown[0]["attempted_at"] == "2026-01-05T08:59:00Z"
    assert "Did this go out?" in shown[0]["rendered"]
    assert "The exact body text." in shown[0]["rendered"]

    for outcome in ("happened", "did_not_happen"):
        response = rig.call("POST", f"/api/operations/{operation}/resolve", {"outcome": outcome})
        assert response.status == 404
    assert get(rig, "/api/uncertain")["operations"] == shown
