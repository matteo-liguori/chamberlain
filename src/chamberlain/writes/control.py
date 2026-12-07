"""Withdrawing operations and ending grants on request (T-11).

`forget` reaches grants and operations through the ordinary write control.
A grant is revoked (a status change, G-2); an operation is cancelled only
before it is prepared, and a dispatched one can never be touched here.
"""

import logging
import sqlite3
from collections.abc import Callable, Iterable

from chamberlain.domain.intents import attachments_of
from chamberlain.domain.operations import (
    MAY_HAVE_HAPPENED_STATES,
    TERMINAL_STATES,
    OperationState,
)
from chamberlain.memory.artifacts import ArtifactService
from chamberlain.ports.clock import Clock
from chamberlain.schema.errors import ChamberlainError, ErrorCode
from chamberlain.store.migrate import stamp
from chamberlain.writes import repo
from chamberlain.writes.audit import AuditChain
from chamberlain.writes.grants import GrantService
from chamberlain.writes.models import OperationRow, WritePolicy
from chamberlain.writes.transitions import build_receipt, move_operation

log = logging.getLogger("chamberlain.writes")


def release_holds(artifacts: ArtifactService | None, op: OperationRow) -> None:
    """Let go of the attachments an operation held (M-11)."""
    if artifacts is None or op.intent_json is None:
        return
    intent = op.intent()
    for attachment in attachments_of(intent):
        try:
            artifacts.release_owner(attachment.artifact, op.handle)
        except ChamberlainError:
            log.warning("could not release an attachment hold for %s", op.handle)


def cancel_operation(
    db: sqlite3.Connection,
    clock: Clock,
    audit: AuditChain,
    grants: GrantService,
    handle: str,
    *,
    actor: str,
    release: Callable[[OperationRow], None],
) -> OperationRow:
    """`proposed | authorised -> cancelled`; a waiting proposal is withdrawn with it."""
    op = repo.get_operation(db, handle)
    if op is None:
        raise ChamberlainError(ErrorCode.REQUEST_UNKNOWN_HANDLE, "There is no such operation.")
    if op.state in TERMINAL_STATES:
        if op.state is OperationState.CANCELLED:
            return op
        raise ChamberlainError(
            ErrorCode.OPERATION_ALREADY_SETTLED, f"Operation {handle} is already finished."
        )
    if op.state in MAY_HAVE_HAPPENED_STATES:
        raise ChamberlainError(
            ErrorCode.OPERATION_NEEDS_RECONCILE,
            f"Operation {handle} may have happened. Call reconcile; never send again.",
        )
    if op.state is OperationState.PREPARED:
        raise ChamberlainError(
            ErrorCode.REQUEST_WRONG_KIND,
            f"Operation {handle} is already prepared; withdrawing it is too late. Ask the owner.",
        )
    moved = move_operation(
        db,
        clock,
        audit,
        op,
        OperationState.CANCELLED,
        actor=actor,
        summary="Withdrawn before dispatch.",
        receipt_json=build_receipt(op, OperationState.CANCELLED, stamp(clock)),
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
    release(moved)
    return moved


class Control:
    """The write control service (T-11)."""

    def __init__(
        self,
        db: sqlite3.Connection,
        clock: Clock,
        audit: AuditChain,
        policy: WritePolicy,
        artifacts: ArtifactService | None = None,
    ) -> None:
        self._db = db
        self._clock = clock
        self._audit = audit
        self._artifacts = artifacts
        self._grants = GrantService(db, clock, audit, policy)

    def revoke_grant(self, handle: str, *, actor: str) -> None:
        self._grants.revoke(handle, actor=actor)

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
            release=lambda op: release_holds(self._artifacts, op),
        )
