from datetime import timedelta

import pytest
from viewer_rig import MAIL, Rig

from chamberlain.domain.grant_rules import intent_hash
from chamberlain.domain.grants import GrantState
from chamberlain.domain.intents import MailSend
from chamberlain.domain.operations import OperationState
from chamberlain.memory.cards import CardService
from chamberlain.runs.report_repo import waiting_for_owner
from chamberlain.schema.errors import ChamberlainError
from chamberlain.schema.tools import ActionView, AskKind, OpenResponse, StartResponse
from chamberlain.store.migrate import stamp
from chamberlain.writes import held, repo


def make_action(
    rig: Rig, title: str, *, for_owner: bool = True, ask: AskKind = "question"
) -> tuple[str, int]:
    service = CardService(rig.ctx.db, rig.clock)
    card = service.create(title=title + " context")
    added = service.add_action(
        card.handle, None, title=title, due_at=None, snooze_until=None, for_owner=for_owner, ask=ask
    )
    return added.actions[0].handle, added.version


def hold_reply(
    rig: Rig, *, action: str | None = None, body: str = "First proposal.\r\n"
) -> tuple[str, str, str]:
    intent = MailSend(
        source=MAIL,
        to=("stranger@example.org",),
        cc=("copied@example.org",),
        subject="Dates",
        body=body,
    )
    result = rig.engine().propose_intent(intent, hold_for_owner=True, hold_for=action)
    assert result.grant is not None
    assert result.operation is not None
    return result.grant.handle, result.content_sha256, result.operation.handle


def test_edit_keeps_the_handles_and_only_the_new_digest_sends_once(rig: Rig) -> None:
    action, _ = make_action(rig, "Approve dates")
    grant, digest, old_op = hold_reply(rig, action=action)
    cards = rig.call("GET", "/api/owner").body["cards"]
    assert len(cards) == 1
    card = cards[0]
    assert (card["kind"], card["handle"], card["content_sha256"], card["body"]) == (
        "draft",
        grant,
        digest,
        "First proposal.\r\n",
    )
    assert "Cc: copied@example.org" in card["headers"]
    assert "Subject: Dates" in card["headers"]
    path = f"/api/owner/{grant}/send"
    edited = "  Café is good.\n\nThanks!  \n"
    request = {"content_sha256": digest, "body": edited}
    assert rig.call("POST", path, request, origin="https://example.org").status == 403
    rejected = rig.call("POST", path, request | {"content_sha256": "0" * 64})
    assert rejected.status == 409
    assert not rig.fake.world.submissions

    approved = rig.call("POST", path, request)
    assert approved.status == 200, approved.body
    assert approved.body["send"]["result"] == "sent"
    assert approved.body["grant"] == grant
    assert approved.body["send"]["operation"] == old_op
    sent_op = rig.engine().get(old_op)
    sent_intent = sent_op.intent()
    assert isinstance(sent_intent, MailSend)
    assert sent_op.state is OperationState.CONFIRMED
    assert sent_op.intent_sha256 != digest
    assert sent_op.intent_sha256 == intent_hash(sent_intent)
    assert sent_intent.body == edited
    assert rig.engine().grants.get(grant).state is GrantState.SPENT
    assert rig.call("POST", path, request).status == 409
    assert (
        rig.call("POST", f"/api/grants/{grant}/confirm", {"content_sha256": digest}).status == 409
    )
    assert len(rig.fake.world.submissions) == 1
    sent = [message for message in rig.fake.world.mail[MAIL] if message.folder_id == "f-sent"]
    assert [message.body for message in sent] == [edited]
    assert rig.rows("SELECT state FROM actions WHERE handle = ?", action)[0][0] == "done"
    assert rig.call("GET", "/api/owner").body["cards"] == []


def test_agent_amend_edits_the_held_send_in_place(rig: Rig) -> None:
    action, _ = make_action(rig, "Approve dates")
    grant, digest, op = hold_reply(rig, action=action)
    intent = rig.engine().get(op).intent()
    assert isinstance(intent, MailSend)
    amended = held.amend(rig.engine(), op, intent.model_copy(update={"body": "Shorter."}))
    assert amended.operation is not None
    assert amended.grant is not None
    assert (amended.operation.handle, amended.grant.handle) == (op, grant)
    assert amended.content_sha256 != digest
    stored = rig.engine().get(op).intent()
    assert isinstance(stored, MailSend)
    assert stored.body == "Shorter."
    assert rig.engine().grants.get(grant).state is GrantState.PROPOSED
    cards = rig.call("GET", "/api/owner").body["cards"]
    assert [(c["handle"], c["body"]) for c in cards] == [(grant, "Shorter.")]
    path = f"/api/owner/{grant}/send"
    assert rig.call("POST", path, {"content_sha256": digest}).status == 409
    assert not rig.fake.world.submissions
    sent = rig.call("POST", path, {"content_sha256": amended.content_sha256})
    assert sent.status == 200, sent.body
    assert rig.call("POST", path, {"content_sha256": amended.content_sha256}).status == 409
    assert len(rig.fake.world.submissions) == 1
    with pytest.raises(ChamberlainError):
        held.amend(rig.engine(), op, intent)


def test_approve_all_sends_each_draft_once_and_reports_the_one_that_cannot_go(rig: Rig) -> None:
    first, first_digest, _ = hold_reply(rig)
    second, second_digest, _ = hold_reply(rig, body="Another reply.")
    stale = {"handle": second, "content_sha256": "0" * 64}
    drafts = [{"handle": first, "content_sha256": first_digest}, stale]
    done = rig.call("POST", "/api/owner/send-all", {"drafts": drafts}).body["results"]
    assert done[0]["send"]["result"] == "sent"
    assert "error" in done[1]
    drafts[1] = {"handle": second, "content_sha256": second_digest}
    done = rig.call("POST", "/api/owner/send-all", {"drafts": drafts}).body["results"]
    assert "error" in done[0]
    assert done[1]["send"]["result"] == "sent"
    assert len(rig.fake.world.submissions) == 2


def test_withdrawing_a_held_send_drops_its_ask_from_the_waiting_list(rig: Rig) -> None:
    action, _ = make_action(rig, "Approve dates")
    _, _, op = hold_reply(rig, action=action)
    assert [a.action for a in waiting_for_owner(rig.ctx.db, stamp(rig.clock))] == [action]
    rig.ctx.services.writes.cancel_operation(op, actor="agent:test")
    assert waiting_for_owner(rig.ctx.db, stamp(rig.clock)) == []


def test_discard_winning_during_read_only_edit_preparation_prevents_replacement(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    grant, digest, op = hold_reply(rig)
    prepare = held.prepare_edit

    def discard_during_prepare(*args):
        edit = prepare(*args)
        discarded = rig.call("POST", f"/api/owner/{grant}/discard", {"content_sha256": digest})
        assert discarded.status == 200, discarded.body
        return edit

    monkeypatch.setattr(held, "prepare_edit", discard_during_prepare)
    assert (
        rig.call(
            "POST",
            f"/api/owner/{grant}/send",
            {"content_sha256": digest, "body": "Edited after opening."},
        ).status
        == 409
    )
    assert rig.engine().get(op).state is OperationState.CANCELLED
    assert len(repo.grants_in_states(rig.ctx.db, list(GrantState))) == 1
    assert not rig.fake.world.submissions


def test_edit_cannot_refresh_a_lapsed_draft(rig: Rig) -> None:
    grant, digest, _ = hold_reply(rig)
    rig.clock.advance(seconds=timedelta(days=7).total_seconds())
    assert rig.call("GET", "/api/owner").body["cards"] == []
    assert (
        rig.call(
            "POST", f"/api/owner/{grant}/send", {"content_sha256": digest, "body": "A stale edit."}
        ).status
        == 409
    )
    assert not rig.fake.world.submissions


def test_owner_responses_preserve_the_outcome_and_agent_can_open_it(rig: Rig) -> None:
    ask, version = make_action(rig, "Which date works?")
    task, task_version = make_action(rig, "Call the dentist", ask="reminder")
    plain, plain_version = make_action(rig, "File this", for_owner=False)
    cards = rig.call("GET", "/api/owner").body["cards"]
    assert {row["handle"]: row["ask"] for row in cards} == {ask: "question", task: "reminder"}
    assert rig.call("POST", f"/api/owner/{plain}/done", {"version": plain_version}).status == 404
    assert (
        rig.call("POST", f"/api/owner/{ask}/answer", {"answer": "Monday", "version": 1}).status
        == 409
    )
    response = rig.call(
        "POST", f"/api/owner/{ask}/answer", {"answer": "Monday", "version": version}
    )
    assert response.status == 200
    assert response.body["action"] == ask
    assert response.body["chat"] == "saved"
    assert rig.call("POST", f"/api/owner/{task}/seen", {"version": task_version}).status == 200
    assert rig.call("POST", f"/api/owner/{task}/done", {"version": task_version}).status == 404
    started = rig.app.call("start", {"agent": "codex", "purpose": "interactive"})
    assert started.ok
    assert isinstance(started.data, StartResponse)
    offered = [item for item in started.data.work if item.kind == "owner.action_answered"]
    assert [item.subject for item in offered] == [ask]
    assert offered[0].next.args == {"handle": ask, "part": "summary"}
    for handle, outcome in ((ask, "Monday"), (task, "Seen by the owner.")):
        opened = rig.app.call("open", {"session": started.data.session, "handle": handle})
        assert opened.ok, opened.error
        assert isinstance(opened.data, OpenResponse)
        assert isinstance(opened.data.view, ActionView)
        assert opened.data.view.outcome == outcome
    assert rig.call("GET", "/api/owner").body["cards"] == []
