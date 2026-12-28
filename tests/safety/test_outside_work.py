"""Work outside Chamberlain is not proposed or recorded. A standing permission for it is the
owner's own prompt: only the text they confirmed in the viewer reaches the agent."""

from datetime import UTC, datetime
from typing import Any

from tests.safety.conftest import OWNER, STRANGER, Safe

from chamberlain.domain.grants import GrantKind, Requirement, StandingScope
from chamberlain.domain.intents import IntentKind
from chamberlain.domain.operations import OperationState
from chamberlain.safety.approvals import activate
from chamberlain.schema.errors import ErrorCode
from chamberlain.store.migrate import stamp
from chamberlain.surface.viewer import pages
from chamberlain.writes import repo
from chamberlain.writes.maintenance import maintain


def _given(safe: Safe) -> list[str | None]:
    """The owner prompts a scheduled pass is started with."""
    started = safe.ok("start", agent="test", purpose="scheduled")
    return [p.get("owner_prompt") for p in started.get("owner_permissions", [])]


def _draft(prompt: str) -> dict[str, Any]:
    return {
        "source": "outside:owner",
        "intent_kinds": ["outside.action"],
        "title": "Bin dates",
        "prompt": prompt,
    }


def _answer(safe: Safe, grant: str, verb: str, **text: str) -> Any:
    shown = safe.browser("GET", f"/api/grants/{grant}").body
    body = {"content_sha256": shown["content_sha256"], "title": shown["title"], **text}
    reply = safe.browser("POST", f"/api/grants/{grant}/{verb}", body)
    assert reply.status == 200, reply.body
    return reply.body


def test_a_send_to_own_addresses_needs_no_click_until_one_other_address_joins(safe: Safe) -> None:
    mine = safe.propose(intent=safe.send_intent(OWNER))
    assert mine["ready"] is True
    assert safe.needs_you() == []
    safe.ok("do", operation=mine["operation"])
    assert safe.sent() == [(OWNER,)]

    hidden = safe.send_intent(OWNER, body="Again.") | {"bcc": [STRANGER]}
    on_purpose = safe.send_intent(OWNER, body="Look first.")
    for proposed in (
        safe.propose(intent=hidden),
        safe.propose(intent=on_purpose, hold_for_owner=True),
    ):
        assert proposed["ready"] is False
        assert not safe.call("do", operation=proposed["operation"])["ok"]
    assert safe.sent() == [(OWNER,)]


def test_an_agents_draft_counts_only_as_the_owner_confirmed_it(safe: Safe) -> None:
    grant = safe.propose(standing=_draft("Read the dates and pay the bill."))["grant"]
    assert _given(safe) == []

    words = "Each Monday, read the bin dates.\n\n  Pay nothing."
    _answer(safe, grant, "confirm", prompt=words)
    assert _given(safe) == [words]
    assert safe.ok("open", handle=grant)["view"]["prompt"] == words
    chat = safe.ok("start", agent="test")["owner_permissions"]
    assert chat == [{"grant": grant, "title": "Bin dates"}]


def test_the_owner_writes_edits_and_revokes_a_prompt(safe: Safe) -> None:
    body = {"title": "Bin dates", "prompt": "Read the bin dates."}
    written = safe.browser("POST", "/api/grants", body)
    assert written.status == 200, written.body
    assert _given(safe) == ["Read the bin dates."]

    edited = _answer(safe, written.body["handle"], "edit", prompt="Read them monthly.")
    assert _given(safe) == ["Read them monthly."], "the replaced text is no longer in force"
    _answer(safe, edited["handle"], "revoke")
    assert _given(safe) == []


def test_a_single_outside_action_is_refused_plainly(safe: Safe) -> None:
    reply = safe.call("propose", intent={"kind": "outside.action", "where": "a portal"})
    assert reply["error"]["code"] == ErrorCode.REQUEST_INVALID.value
    assert "just do it" in reply["error"]["fix"]
    assert "standing permission" in reply["error"]["fix"]


OLD_SCOPE = (
    '{"categories":["form_fill"],"intent_kinds":["outside.action"],"source":"outside:owner",'
    '"summary":"Fill in the bin form.","title":"Council forms","where":"council portal"}'
)
OLD_ACTION = (
    '{"accepts_terms":false,"category":"form_fill","enters_password":false,"kind":"outside.action",'
    '"pays":false,"source":"outside:owner","what":"Fill in the bin form","where":"council portal"}'
)


def _old_grant(safe: Safe, handle: str, kind: GrantKind, sha: str, scope: str | None) -> None:
    repo.insert_grant(
        safe.ctx.db,
        handle=handle,
        kind=kind,
        source_id="outside:owner",
        title="Council forms",
        summary="Fill in the bin form.",
        requirement=Requirement.HUMAN_CONFIRMATION,
        content_sha256=sha,
        scope_json=scope,
        card=None,
        supersedes=None,
        proposed_by="agent:test",
        proposed_at=stamp(safe.clock),
    )


def _old_action(safe: Safe, handle: str, sha: str, state: OperationState) -> None:
    repo.insert_operation(
        safe.ctx.db,
        handle=handle,
        idempotency_key=handle,
        kind=IntentKind.OUTSIDE_ACTION,
        source_id="outside:owner",
        card=None,
        session=None,
        intent_sha256=sha,
        intent_json=OLD_ACTION,
        refs_json="{}",
        at=stamp(safe.clock),
    )
    safe.ctx.db.execute("UPDATE operations SET state = ? WHERE handle = ?", (state.value, handle))


def test_records_from_before_the_prompt_still_load(safe: Safe) -> None:
    _old_grant(safe, "grant_oldstanding00", GrantKind.STANDING, "1" * 64, OLD_SCOPE)
    activate(safe.ctx, "grant_oldstanding00")
    _old_grant(safe, "grant_oldpending000", GrantKind.ONE_OFF, "2" * 64, None)
    _old_action(safe, "op_oldpending000000", "2" * 64, OperationState.PROPOSED)
    _old_action(safe, "op_olddone000000000", "3" * 64, OperationState.AGENT_REPORTED)

    [prompt] = _given(safe)
    assert prompt == (
        "Where: council portal\nKinds of action: filling in a form (not sending it)\n"
        "Allows: Fill in the bin form."
    )
    assert safe.browser("GET", "/api/report").body["to_confirm"] == [], (
        "no button that does nothing"
    )
    shown = pages.timeline(safe.ctx, "UTC", None, 14)["days"]
    assert [i["title"] for d in shown for i in d["items"] if i["kind"] == "outside"] == [
        "Outside: council portal - Fill in the bin form"
    ]
    maintain(safe.ctx)
    states = safe.rows("SELECT state FROM grants WHERE handle = 'grant_oldpending000'")
    assert states[0][0] == "lapsed"


def test_an_old_permission_never_reads_wider_than_its_owner_confirmed() -> None:
    scope = StandingScope.model_validate_json(OLD_SCOPE.replace("form_fill", "portal_read"))
    before = scope.outside_prompt(datetime(2026, 12, 2, tzinfo=UTC))
    after = scope.outside_prompt(datetime(2026, 12, 22, tzinfo=UTC))
    assert "signing in to read something" in str(before)
    assert "entering a credential" in str(after)
