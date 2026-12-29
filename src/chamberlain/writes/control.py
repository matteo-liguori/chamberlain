"""Withdrawing operations and ending grants on request (T-11).

`forget` reaches grants and operations through the ordinary write control.
A grant is revoked (a status change, G-2); an operation is cancelled only
before it is prepared. A dispatched one stays, except mailbox upkeep whose outcome
is unclear: that can be let go, claiming nothing.
"""

import contextlib
import logging
import sqlite3
from collections.abc import Iterable

from chamberlain.domain.grants import GrantState
from chamberlain.domain.intents import IntentKind, attachments_of
from chamberlain.domain.operations import (
    MAY_HAVE_HAPPENED_STATES,
    TERMINAL_STATES,
    OperationState,
)
from chamberlain.memory.artifacts import ArtifactService
from chamberlain.memory.cards import CardService
from chamberlain.ports.clock import Clock
from chamberlain.safety.grants import GrantService
from chamberlain.schema.errors import ChamberlainError, ErrorCode
from chamberlain.store.migrate import stamp
from chamberlain.writes import repo
from chamberlain.writes.audit import AuditLog
from chamberlain.writes.models import GrantRow, OperationRow
from chamberlain.writes.transitions import build_receipt, move_operation

log = logging.getLogger("chamberlain.writes")

UPKEEP = frozenset({IntentKind.MAIL_MOVE, IntentKind.MAIL_TRASH, IntentKind.MAIL_MARK_READ})
"""Changes inside the owner's own mailbox: reversible, and nobody else hears of them."""


def release_holds(artifacts: ArtifactService, op: OperationRow) -> None:
    """Let go of the attachments an operation held (M-11)."""
    if op.intent_json is None or op.kind is IntentKind.OUTSIDE_ACTION:
        return  # an old outside action's request is no longer a write intent
    for attachment in attachments_of(op.intent()):
        try:
            artifacts.release_owner(attachment.artifact, op.handle)
        except ChamberlainError:
            log.warning("could not release an attachment hold for %s", op.handle)


def close_ask(db: sqlite3.Connection, clock: Clock, grant: GrantRow) -> None:
    """A withdrawn held draft ends the owner's ask for it, so `start` stops listing it."""
    live = repo.grants_in_states(db, (GrantState.PROPOSED,))
    if grant.is_held and grant.action and not any(g.action == grant.action for g in live):
        with contextlib.suppress(ChamberlainError):  # already finished
            CardService(db, clock).finish_action(grant.action, None, "Draft withdrawn.")


def require_operation(db: sqlite3.Connection, handle: str) -> OperationRow:
    op = repo.get_operation(db, handle)
    if op is None:
        raise ChamberlainError(ErrorCode.REQUEST_UNKNOWN_HANDLE, "There is no such operation.")
    return op


def needs_reconcile(handle: str) -> ChamberlainError:
    return ChamberlainError(
        ErrorCode.OPERATION_NEEDS_RECONCILE,
        f"Operation {handle} may have happened. Call reconcile; never send again.",
    )


def cancel_operation(
    db: sqlite3.Connection,
    clock: Clock,
    audit: AuditLog,
    grants: GrantService,
    handle: str,
    *,
    actor: str,
    artifacts: ArtifactService,
) -> OperationRow:
    """`proposed | authorised -> cancelled`; a waiting proposal is withdrawn with it.
    Unclear upkeep nobody is working on ends `abandoned`."""
    op = require_operation(db, handle)
    if op.state in TERMINAL_STATES:
        if op.state is OperationState.CANCELLED:
            return op
        raise ChamberlainError(
            ErrorCode.OPERATION_ALREADY_SETTLED, f"Operation {handle} is already finished."
        )
    if op.state in MAY_HAVE_HAPPENED_STATES:
        if op.kind not in UPKEEP:
            raise needs_reconcile(handle)
        to, summary = OperationState.ABANDONED, "Let go; it may have happened."
    else:
        to, summary = OperationState.CANCELLED, "Withdrawn before dispatch."
    moved = move_operation(
        db,
        clock,
        audit,
        op,
        to,
        actor=actor,
        summary=summary,
        expected_lease=None,
        receipt_json=build_receipt(op, to, stamp(clock)),
    )
    if moved is None:
        refreshed = repo.get_operation(db, handle)
        if refreshed is not None and refreshed.state is OperationState.CANCELLED:
            return refreshed
        raise ChamberlainError(
            ErrorCode.REQUEST_WRONG_KIND,
            f"Operation {handle} moved on before it could be withdrawn. Ask the owner.",
        )
    waiting = repo.proposed_one_off(db, op.source_id, op.intent_sha256)
    if waiting is not None:
        grants.revoke(waiting.handle, actor=actor)
        close_ask(db, clock, waiting)
    release_holds(artifacts, moved)
    return moved


class Control:
    """The write control service (T-11)."""

    def __init__(
        self,
        db: sqlite3.Connection,
        clock: Clock,
        audit: AuditLog,
        artifacts: ArtifactService,
    ) -> None:
        self._db = db
        self._clock = clock
        self._audit = audit
        self._artifacts = artifacts
        self._grants = GrantService(db, clock, audit)

    def revoke_grant(self, handle: str, *, actor: str) -> None:
        self._grants.revoke(handle, actor=actor)
        if (grant := repo.get_grant(self._db, handle)) is not None:
            close_ask(self._db, self._clock, grant)

    def own_addresses(self, source: str) -> frozenset[str]:
        return repo.own_addresses(self._db, source)

    def learn_recipients(self, source: str, addresses: Iterable[str]) -> int:
        own = repo.own_addresses(self._db, source)
        wanted = (
            a for a in addresses if a.strip().lower() not in own and not a.endswith(".invalid")
        )
        return repo.seed_known_recipients(self._db, source, wanted, stamp(self._clock))

    def cancel_operation(self, handle: str, *, actor: str) -> None:
        cancel_operation(
            self._db,
            self._clock,
            self._audit,
            self._grants,
            handle,
            actor=actor,
            artifacts=self._artifacts,
        )
