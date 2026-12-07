"""The life of a permission: proposed, used, ended. Status changes only, never deletion.

The agent's tools reach this module: they may propose a permission, withdraw or revoke one, and
the engine marks a one-off spent. Nothing here makes a permission active: only the owner does
that, in the viewer (`safety.approvals`). A permission's kind, scope and content hash never
change once it is active. A standing permission has no review and no timer: it lasts until the
owner revokes it (D9), or until the expiry stored on it before then.
"""

import sqlite3
from datetime import datetime, timedelta

from chamberlain.domain.canonical import canonical_json, content_hash
from chamberlain.domain.grants import (
    GRANT_TRANSITIONS,
    GrantKind,
    GrantState,
    Requirement,
    StandingScope,
)
from chamberlain.domain.handles import HandleKind, new_handle
from chamberlain.domain.operations import OperationState
from chamberlain.domain.timefmt import ts
from chamberlain.limits import GRANT_COMPACT_DAYS, PROPOSAL_LAPSE_DAYS
from chamberlain.memory import repo as memory_repo
from chamberlain.memory.cards import CardService
from chamberlain.ports.clock import Clock
from chamberlain.schema.errors import ChamberlainError, ErrorCode
from chamberlain.store.db import transaction
from chamberlain.store.migrate import stamp
from chamberlain.writes import repo
from chamberlain.writes.audit import AuditChain
from chamberlain.writes.models import GrantRow
from chamberlain.writes.transitions import build_receipt, move_operation


class GrantService:
    """Everything but approval that changes a grant, each change audited in its transaction."""

    def __init__(self, db: sqlite3.Connection, clock: Clock, audit: AuditChain) -> None:
        self._db = db
        self._clock = clock
        self._audit = audit

    # --- creating -----------------------------------------------------------------

    def propose_one_off(
        self,
        *,
        source_id: str,
        intent_sha256: str,
        title: str,
        summary: str,
        card: str | None,
        actor: str,
        action: str | None = None,
        hold_for_owner: bool = False,
    ) -> GrantRow:
        """A one-off bound to exactly one content hash. Held for the owner, it is a draft in
        Needs you; `action` is the owner's card action that asks them to approve it."""
        return self._create(
            GrantKind.ONE_OFF,
            source_id=source_id,
            content_sha256=intent_sha256,
            title=title,
            summary=summary,
            card=card,
            actor=actor,
            action=action,
            hold_for_owner=hold_for_owner,
        )

    def propose_standing(
        self,
        scope: StandingScope,
        *,
        card: str | None,
        supersedes: str | None,
        actor: str,
    ) -> GrantRow:
        if supersedes is not None:
            old = self.get(supersedes)
            if old.kind is not GrantKind.STANDING:
                raise ChamberlainError(ErrorCode.REQUEST_WRONG_KIND, "Only a standing grant.")
        return self._create(
            GrantKind.STANDING,
            source_id=scope.source,
            content_sha256=content_hash(scope),
            scope_json=canonical_json(scope),
            title=scope.title,
            summary=scope.summary,
            card=card if card is not None else scope.card,
            supersedes=supersedes,
            actor=actor,
        )

    def propose_standing_once(self, scope: StandingScope, actor: str) -> str | None:
        """Propose the standing grant unless this scope was ever proposed for its mailbox, in any
        state (a declined or revoked one is not proposed again). Returns the handle proposed."""
        if repo.has_scope_grant(self._db, scope.source, scope):
            return None
        return self.propose_standing(scope, card=None, supersedes=None, actor=actor).handle

    def _create(
        self,
        kind: GrantKind,
        *,
        source_id: str,
        content_sha256: str,
        title: str,
        summary: str,
        card: str | None,
        actor: str,
        scope_json: str | None = None,
        supersedes: str | None = None,
        action: str | None = None,
        hold_for_owner: bool = False,
    ) -> GrantRow:
        handle = new_handle(HandleKind.GRANT)
        with transaction(self._db):
            repo.insert_grant(
                self._db,
                handle=handle,
                kind=kind,
                source_id=source_id,
                title=title[:80],
                summary=summary[:300],
                requirement=Requirement.HUMAN_CONFIRMATION,
                content_sha256=content_sha256,
                scope_json=scope_json,
                card=card,
                supersedes=supersedes,
                proposed_by=actor,
                proposed_at=stamp(self._clock),
                action=action,
                hold_for_owner=hold_for_owner,
            )
            self._audit.append(
                actor=actor,
                kind="grant.proposed",
                subject=handle,
                summary=f"{kind.value} grant proposed; waits for the owner.",
                payload_sha256=content_sha256,
            )
        return self.get(handle)

    # --- reading ------------------------------------------------------------------

    def get(self, handle: str) -> GrantRow:
        grant = repo.get_grant(self._db, handle)
        if grant is None:
            raise ChamberlainError(ErrorCode.REQUEST_UNKNOWN_HANDLE, "There is no such grant.")
        return grant

    # --- ending -------------------------------------------------------------------

    def decline(self, handle: str, *, actor: str) -> GrantRow:
        """`proposed -> declined`; the operation waiting for it is cancelled."""
        with transaction(self._db):
            grant = self.get(handle)
            if grant.state is not GrantState.PROPOSED:
                raise ChamberlainError(
                    ErrorCode.GRANT_NOT_ACTIVE, "Only a proposal can be declined."
                )
            self.end(grant, GrantState.DECLINED, actor=actor, reason="declined")
            self._cancel_waiting(grant, actor)
            return self.get(handle)

    def revoke(self, handle: str, *, actor: str) -> GrantRow:
        """End a grant at the owner's or agent's request. Idempotent on an ended grant."""
        with transaction(self._db):
            grant = self.get(handle)
            if grant.state is GrantState.PROPOSED:
                self.end(grant, GrantState.DECLINED, actor=actor, reason="withdrawn")
                self._cancel_waiting(grant, actor)
                self._close_held_action(grant)
            elif grant.state in (GrantState.ACTIVE, GrantState.SUSPENDED):
                self.end(grant, GrantState.REVOKED, actor=actor, reason="revoked")
            return self.get(handle)

    def mark_spent(self, handle: str, *, actor: str) -> None:
        """A one-off whose operation is confirmed becomes `spent`."""
        with transaction(self._db):
            grant = self.get(handle)
            if grant.kind is GrantKind.ONE_OFF and grant.state is GrantState.ACTIVE:
                self.end(grant, GrantState.SPENT, actor=actor, reason="spent")

    def end(self, grant: GrantRow, to: GrantState, *, actor: str, reason: str) -> None:
        if to not in GRANT_TRANSITIONS[grant.state]:
            raise ChamberlainError(ErrorCode.INTERNAL_UNEXPECTED, "Illegal grant transition.")
        moved = repo.update_grant(
            self._db, grant.handle, grant.state, state=to.value, ended_at=stamp(self._clock)
        )
        if not moved:
            raise ChamberlainError(ErrorCode.GRANT_NOT_ACTIVE, "That grant changed.")
        self._audit.append(
            actor=actor,
            kind=f"grant.{to.value}",
            subject=grant.handle,
            summary=f"Grant {reason}.",
            payload_sha256=grant.content_sha256,
        )
        suggestion = memory_repo.action_for_permission(self._db, grant.handle)
        if suggestion is not None:
            CardService(self._db, self._clock).finish_action(
                suggestion["handle"], None, f"Permission {to.value}."
            )

    def _close_held_action(self, grant: GrantRow) -> None:
        """A withdrawn draft no longer needs the owner: close its action unless another holds it."""
        action = memory_repo.get_action(self._db, grant.action) if grant.action else None
        if (
            action is None
            or action["state"] != "open"
            or any(
                g.action == grant.action
                for g in repo.grants_in_states(self._db, (GrantState.PROPOSED,))
            )
        ):
            return
        CardService(self._db, self._clock).finish_action(
            str(action["handle"]), None, "Draft withdrawn by the agent."
        )

    def _cancel_waiting(self, grant: GrantRow, actor: str) -> None:
        """The proposed operation a one-off was made for is cancelled with it."""
        if grant.kind is not GrantKind.ONE_OFF:
            return
        if (
            not grant.is_held
            and repo.held_one_off(self._db, grant.source_id, grant.content_sha256) is not None
        ):
            return
        op = repo.operation_for_grant_hash(self._db, grant.source_id, grant.content_sha256)
        if op is None:
            return
        now = stamp(self._clock)
        move_operation(
            self._db,
            self._clock,
            self._audit,
            op,
            OperationState.CANCELLED,
            actor=actor,
            summary="The proposal ended without permission.",
            receipt_json=build_receipt(op, OperationState.CANCELLED, now),
            error_code=ErrorCode.GRANT_NOT_ACTIVE.value,
        )

    # --- time-driven changes (the sweep) -------------------------------------------

    def sweep(self) -> int:
        """Lapse, expire, close card-bound grants, compact. Returns changes made."""
        now = self._clock.now()
        changed = 0
        with transaction(self._db):
            for grant in repo.grants_in_states(
                self._db, (GrantState.PROPOSED, GrantState.ACTIVE, GrantState.SUSPENDED)
            ):
                changed += self.sweep_one(grant, now)
            before = ts(now - timedelta(days=GRANT_COMPACT_DAYS))
            for handle in repo.compactable_grants(self._db, before):
                grant = self.get(handle)
                repo.compact_grant(self._db, handle, stamp(self._clock), grant.title)
                changed += 1
        return changed

    def sweep_one(self, grant: GrantRow, now: datetime) -> int:
        if grant.state is GrantState.PROPOSED:
            if now >= grant.proposed_at + timedelta(days=PROPOSAL_LAPSE_DAYS):
                self.end(grant, GrantState.LAPSED, actor="system:tick", reason="lapsed")
                self._cancel_waiting(grant, "system:tick")
                return 1
            return 0
        if grant.card is not None and repo.card_state(self._db, grant.card) == "closed":
            self.end(grant, GrantState.REVOKED, actor="system:tick", reason="card closed")
            return 1
        if grant.expires_at is not None and grant.expires_at <= now:
            self.end(grant, GrantState.EXPIRED, actor="system:tick", reason="expired")
            return 1
        return 0
