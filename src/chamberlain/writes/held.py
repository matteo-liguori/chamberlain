"""Held sends: a send waits in Chamberlain, in the viewer's Needs you, until the owner approves it.

Every send to others that no standing permission covers is held (D1). The agent may also hold one
on purpose, with `hold_for_owner` or `action` (the owner's card action that asks them to approve
it); then no standing permission releases it. Either way a one-off grant is bound to the exact
content, which only the owner's confirmation in the viewer can activate. When the owner confirms,
`send_approved` sends exactly the stored intent once, as `system:approved-send`, and finishes
the action. A failure or an uncertain outcome leaves the action open with a note.
"""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass
from datetime import timedelta
from typing import Final, Literal

from chamberlain.app.context import Context
from chamberlain.domain.actors import agent_actor
from chamberlain.domain.grants import GrantKind, GrantState, Requirement
from chamberlain.domain.intents import IntentKind, MailSend, WriteIntent, attachments_of
from chamberlain.domain.operations import MAY_HAVE_HAPPENED_STATES, OperationState
from chamberlain.domain.timefmt import parse
from chamberlain.limits import PROPOSAL_LAPSE_DAYS
from chamberlain.memory.cards import ACTION_FINISHED, CardService
from chamberlain.safety.authorise import Deny
from chamberlain.safety.policy import intent_hash
from chamberlain.schema.errors import ChamberlainError, ErrorCode
from chamberlain.store.db import transaction
from chamberlain.writes import core, kinds, repo
from chamberlain.writes.models import GrantRow, OperationRow, Proposal, WritePolicy
from chamberlain.writes.render import grant_summary, grant_title

ACTOR: Final = "system:approved-send"
_SENDABLE: Final = frozenset({OperationState.PROPOSED, OperationState.AUTHORISED})


# --- holding --------------------------------------------------------------------------------


def check_hold(db: sqlite3.Connection, intent: WriteIntent, card: str | None, action: str) -> str:
    """The card the held send belongs to: the action's own. Refuses anything else."""
    if not isinstance(intent, MailSend):
        raise ChamberlainError(
            ErrorCode.REQUEST_INVALID,
            "Only a mail.send can wait for the owner's approval.",
            fix="Leave action out, or propose the reply as mail.send.",
            field="action",
        )
    row = db.execute(
        "SELECT card, state, for_owner FROM actions WHERE handle = ?", (action,)
    ).fetchone()
    if row is None or str(row["state"]) != "open" or not int(row["for_owner"]):
        why = (
            ACTION_FINISHED
            if row is not None and str(row["state"]) != "open"
            else "That action is not one waiting for the owner."
            if row is not None
            else "No such action."
        )
        raise ChamberlainError(
            ErrorCode.REQUEST_INVALID,
            why,
            fix="Add an action with action_fields.ask set, titled with the ask, then propose.",
            field="action",
        )
    owner_card = str(row["card"])
    if card is not None and card != owner_card:
        raise ChamberlainError(
            ErrorCode.REQUEST_INVALID,
            "The action belongs to another card.",
            fix="Leave card out, or give the action's own card.",
            field="card",
        )
    return owner_card


def propose_held(
    engine: core.Engine,
    intent: WriteIntent,
    sha: str,
    card: str | None,
    action: str | None,
) -> GrantRow:
    """Inside the proposal's transaction: the one-off that holds it, unless one exists."""
    prior = repo.held_one_off(engine.db, intent.source, sha)
    if prior is not None:
        if action is not None and action != prior.action:
            raise ChamberlainError(
                ErrorCode.OPERATION_ALREADY_SETTLED,
                "This exact draft already has a different owner approval.",
            )
        return prior
    return engine.grants.propose_one_off(
        source_id=intent.source,
        intent_sha256=sha,
        title=grant_title(intent),
        summary=grant_summary(intent),
        card=card,
        actor=engine.actor(),
        action=action,
        hold_for_owner=True,
    )


def hold_existing(
    engine: core.Engine, op: OperationRow, intent: WriteIntent, action: str | None
) -> None:
    """The same send proposed again with an action: hold it, if it has not gone yet."""
    with transaction(engine.db):
        if engine.get(op.handle).state is not OperationState.PROPOSED:
            return
        if action is not None:
            check_hold(engine.db, intent, op.card, action)
        propose_held(engine, intent, op.intent_sha256, op.card, action)


def pending_draft(ctx: Context, grant: GrantRow) -> OperationRow | None:
    """The pending held operation for this exact grant, including the proposal deadline."""
    if (
        not grant.is_held
        or grant.kind is not GrantKind.ONE_OFF
        or grant.state is not GrantState.PROPOSED
        or ctx.clock.now() >= grant.proposed_at + timedelta(days=PROPOSAL_LAPSE_DAYS)
        or (grant.card is not None and repo.card_state(ctx.db, grant.card) != "open")
    ):
        return None
    op = repo.operation_for_grant_hash(ctx.db, grant.source_id, grant.content_sha256)
    if op is None or op.kind is not IntentKind.MAIL_SEND or op.card != grant.card:
        return None
    if grant.action is not None:
        try:
            check_hold(ctx.db, op.intent(), grant.card, grant.action)
        except ChamberlainError:
            return None
    return op


def count_standalone_for_pass(ctx: Context, session: str, started_at: str, finished_at: str) -> int:
    """Pending standalone owner asks created by this scheduled pass."""
    start, finish = parse(started_at), parse(finished_at)
    actor = agent_actor(session)
    return sum(
        1
        for grant in repo.grants_in_states(ctx.db, (GrantState.PROPOSED,))
        if grant.action is None
        and grant.hold_for_owner
        and grant.proposed_by == actor
        and start <= grant.proposed_at <= finish
        and pending_draft(ctx, grant) is not None
    )


@dataclass(frozen=True)
class DraftEdit:
    intent: MailSend
    sha: str
    refs: dict[str, str]


def prepare_edit(engine: core.Engine, op: OperationRow, intent: MailSend) -> DraftEdit:
    """Check the edited body and duplicate scan before taking the SQLite write lock."""
    completed, located = kinds.prepare_intent(engine.ctx, intent)
    assert isinstance(completed, MailSend)
    refs = located.to_refs()
    engine.scan_before_storing(
        completed, op.handle, refs, Deny(ErrorCode.GRANT_REQUIRED, Requirement.HUMAN_CONFIRMATION)
    )
    return DraftEdit(completed, intent_hash(completed), refs)


def edit_draft(engine: core.Engine, grant: GrantRow, op: OperationRow, edit: DraftEdit) -> GrantRow:
    """Inside the caller's transaction, once it has checked both still wait: the same operation
    and grant now hold the edited text and its hash, for the owner to confirm."""
    db = engine.db
    if edit.sha == op.intent_sha256:
        return grant
    if repo.live_by_hash(db, op.source_id, edit.sha):
        raise ChamberlainError(
            ErrorCode.OPERATION_ALREADY_SETTLED,
            "Another operation already has that exact draft. Review it before sending.",
        )
    moved = repo.update_operation(
        db,
        op.handle,
        expected_state=OperationState.PROPOSED,
        intent_sha256=edit.sha,
        intent_json=edit.intent.model_dump_json(exclude_none=True),
        refs_json=json.dumps(edit.refs, sort_keys=True),
        updated_at=engine.now(),
    ) and repo.update_grant(
        db,
        grant.handle,
        GrantState.PROPOSED,
        content_sha256=edit.sha,
        title=grant_title(edit.intent)[:80],
        summary=grant_summary(edit.intent)[:300],
    )
    if not moved:
        raise ChamberlainError(ErrorCode.OPERATION_ALREADY_SETTLED, "The draft just changed.")
    before = {a.artifact for a in attachments_of(op.intent())}
    after = {a.artifact for a in attachments_of(edit.intent)}
    artifacts = engine.ctx.services.artifacts
    for artifact in before - after:
        artifacts.release_owner(artifact, op.handle)
    for artifact in after - before:
        artifacts.add_owner(artifact, op.handle)
    engine.audit.append(
        actor=engine.actor(),
        kind="operation.edited",
        subject=op.handle,
        summary=f"Held draft edited in place on {op.source_id}.",
        payload_sha256=edit.sha,
    )
    return repo.get_grant(db, grant.handle) or grant


def amend(engine: core.Engine, handle: str, intent: WriteIntent) -> Proposal:
    """The agent revises a held send: the owner's edit path, on the same operation and grant."""
    ctx = engine.ctx
    op = repo.get_operation(ctx.db, handle)
    grant = None if op is None else repo.held_one_off(ctx.db, op.source_id, op.intent_sha256)
    if op is None or grant is None or pending_draft(ctx, grant) is None:
        raise ChamberlainError(
            ErrorCode.REQUEST_INVALID,
            "That is not a held send still waiting for the owner.",
            field="replaces",
        )
    if not isinstance(intent, MailSend):
        raise ChamberlainError(ErrorCode.REQUEST_INVALID, "Amend with a mail.send.", field="intent")
    edit = prepare_edit(engine, op, intent)
    with transaction(ctx.db):
        fresh = repo.get_grant(ctx.db, grant.handle)
        now = None if fresh is None else pending_draft(ctx, fresh)
        if fresh is None or now is None or now.intent_sha256 != op.intent_sha256:
            raise ChamberlainError(ErrorCode.OPERATION_ALREADY_SETTLED, "The draft just changed.")
        edit_draft(engine, fresh, now, edit)
    return engine.proposal_for(engine.get(handle), edit.intent)


# --- sending once confirmed -----------------------------------------------------------------


@dataclass(frozen=True)
class SendOutcome:
    """What the confirmation did with the approved send, in the owner's words."""

    operation: str
    state: str
    result: Literal["sent", "uncertain", "not_sent"]
    message: str


def _sendable(ctx: Context, grant: GrantRow) -> OperationRow | None:
    for op in reversed(repo.live_by_hash(ctx.db, grant.source_id, grant.content_sha256)):
        if op.kind is IntentKind.MAIL_SEND and op.state in _SENDABLE:
            return op
    return None


def send_approved(
    ctx: Context, grant: GrantRow, policy: WritePolicy | None = None
) -> SendOutcome | None:
    """Send the confirmed one-off's exact send once. None when there is nothing to send.

    A second confirmation, or one after the send went, finds no sendable operation: the
    engine's own state (and its idempotency key from the grant) keeps the send to one.
    """
    if grant.kind is not GrantKind.ONE_OFF or grant.state is not GrantState.ACTIVE:
        return None
    op = _sendable(ctx, grant)
    if op is None:
        return None
    engine = core.Engine(ctx, policy)
    error: ChamberlainError | None = None
    try:
        engine.run(op.intent(), actor=ACTOR, grant=grant.handle, card=op.card)
    except ChamberlainError as raised:
        error = raised
    final = repo.get_operation(ctx.db, op.handle) or op
    outcome = _outcome(ctx, final, error, engine.policy)
    _record(ctx, grant, outcome)
    return outcome


def _outcome(
    ctx: Context, op: OperationRow, error: ChamberlainError | None, policy: WritePolicy
) -> SendOutcome:
    state = op.state.value
    if op.state is OperationState.CONFIRMED:
        at = ctx.clock.now().astimezone(policy.tz).strftime("%H:%M")
        return SendOutcome(op.handle, state, "sent", f"Sent as approved at {at} (local)")
    if op.state in MAY_HAVE_HAPPENED_STATES:
        return SendOutcome(
            op.handle,
            state,
            "uncertain",
            f"The approved send {op.handle} may have gone and is not confirmed yet. "
            "Reconcile it; never send it again.",
        )
    why = error.code.value if error is not None else (op.error_code or state)
    return SendOutcome(
        op.handle,
        state,
        "not_sent",
        f"The approved send {op.handle} was not sent ({why}). Nothing went out.",
    )


def _record(ctx: Context, grant: GrantRow, outcome: SendOutcome) -> None:
    """Finish the linked action on success; otherwise leave it, with a note saying why."""
    ctx.services.audit.append(
        actor=ACTOR,
        kind=f"send.approved.{outcome.result}",
        subject=outcome.operation,
        summary=outcome.message[:200],
        payload_sha256=grant.content_sha256,
    )
    if grant.action is None:
        return
    cards = CardService(ctx.db, ctx.clock)
    try:
        if outcome.result == "sent":
            cards.finish_action(grant.action, None, outcome.message)
        else:
            cards.add_note(grant.action, outcome.message)
    except ChamberlainError:
        # The action was finished or is full of notes: the operation and the audit row
        # still carry the outcome for the next session.
        pass
