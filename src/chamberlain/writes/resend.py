"""The bounded send recheck and the linked, one-authority resend (W-37 to W-41)."""

from __future__ import annotations

import logging
from datetime import timedelta

from chamberlain.domain.intents import MailSend, WriteIntent, attachments_of
from chamberlain.domain.operations import OperationState
from chamberlain.domain.timefmt import ts
from chamberlain.limits import UNCERTAIN_ABANDON_DAYS, UNCERTAIN_SEND_RECHECK_HOURS
from chamberlain.schema.errors import ChamberlainError, ErrorCode
from chamberlain.schema.safelog import log_failure
from chamberlain.writes import core, kinds, repo
from chamberlain.writes.models import OperationRow, Proposal

log = logging.getLogger("chamberlain.writes")


def abandon(engine: core.Engine, op: OperationRow, why: str | None = None) -> OperationRow | None:
    """Close an uncertain operation nothing can resend. It frees no grant and claims nothing."""
    return engine.transition(
        op,
        OperationState.ABANDONED,
        actor="system:tick",
        summary=why
        or f"Closed unsettled after {UNCERTAIN_ABANDON_DAYS} days; nothing can send it again; "
        "no grant was freed.",
    )


def recheck_sends(engine: core.Engine) -> int:
    """The tick's step: each uncertain send old enough gets one more look. Never raises."""
    cutoff = engine.ctx.clock.now() - timedelta(hours=UNCERTAIN_SEND_RECHECK_HOURS)
    looked = 0
    for op in repo.sends_due_recheck(engine.db, ts(cutoff)):
        try:
            _, outcome = core.look_for_send(engine, op, actor="system:tick", record=True)
        except Exception:
            log_failure(log, "re-check failed for %s", op.handle)
            continue
        looked += 1 if outcome is not None else 0
    return looked


def propose_redo(
    engine: core.Engine,
    original: str,
    *,
    card: str | None = None,
) -> Proposal:
    """Send an uncertain, missing send again, on its original authority (W-38).

    Only after the harness's 24-hour look found it missing. The text is the original's, never
    the agent's. The original ends `superseded` only when `do` runs the resend.
    """
    old = engine.get(original)
    intent = _resendable(engine, old)
    existing = repo.resend_of(engine.db, old.handle)
    if existing is not None:
        return engine.proposal_for(existing, intent)
    core.guard_resend(engine, old.handle)
    old = engine.get(old.handle)
    for attachment in attachments_of(intent):
        if not engine.ctx.services.artifacts.info(attachment.artifact).live:
            raise kinds.attachment_expired()
    completed = (
        intent.model_copy(update={"message_id": None}) if isinstance(intent, MailSend) else intent
    )
    return engine.propose_completed(completed, engine.located(old), card or old.card, redo=old)


def _resendable(engine: core.Engine, old: OperationRow) -> WriteIntent:
    """Refuse, with a plain reason, anything that is not an uncertain send awaiting a resend."""
    if old.intent_json is None:
        raise ChamberlainError(
            ErrorCode.REQUEST_WRONG_KIND,
            "Only a write the harness holds the full request of can be done again. "
            "One from the old harness cannot.",
            field="redo_of",
        )
    intent = old.intent()
    if repo.resend_of(engine.db, old.handle) is not None:
        return intent
    if old.redo_of is not None:
        raise ChamberlainError(
            ErrorCode.REQUEST_INVALID,
            "That send was already a resend. Sending it again is the owner's decision.",
            fix="Tell the owner it may not have gone; they can send it again themselves.",
            field="redo_of",
        )
    engine.recover()
    old = engine.get(old.handle)
    core.require_uncertain(old)
    if old.rechecked_at is None:
        raise ChamberlainError(
            ErrorCode.REQUEST_INVALID,
            "Too early. A write is not done again before the harness has looked for it "
            f"after {UNCERTAIN_SEND_RECHECK_HOURS} hours.",
            fix="Wait for the item that says it is missing. Until then do not do it again.",
            field="redo_of",
        )
    return intent
