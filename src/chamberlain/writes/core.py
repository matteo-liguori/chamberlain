"""The write state machine: propose, do, reconcile."""

import json
import logging
import os
import secrets
import sqlite3
import time
from collections.abc import Callable, Mapping
from dataclasses import replace
from datetime import timedelta
from typing import Final

from chamberlain.app.context import Context
from chamberlain.domain.actors import agent_actor
from chamberlain.domain.canonical import sha256_bytes, sha256_text
from chamberlain.domain.capabilities import CapabilityName
from chamberlain.domain.grants import GrantKind, GrantState, Requirement, StandingScope
from chamberlain.domain.handles import HandleKind, new_handle
from chamberlain.domain.intents import (
    IntentKind,
    MailMarkRead,
    MailSend,
    WriteIntent,
    attachments_of,
)
from chamberlain.domain.operations import (
    MAY_HAVE_HAPPENED_STATES,
    TERMINAL_STATES,
    DispatchOutcome,
    DispatchResult,
    OperationState,
    Prepared,
    ProviderReceipt,
    ReconcileResult,
    ReconcileStatus,
    recheck_text,
)
from chamberlain.domain.timefmt import ts
from chamberlain.limits import (
    ABSENCE_MARGIN_SECONDS,
    CONNECTOR_DEADLINE_SECONDS,
    REPEAT_WINDOW_HOURS,
    SETTLE_AFTER_MINUTES,
)
from chamberlain.memory.cards import ACTION_FINISHED
from chamberlain.ports.clock import ManualClock
from chamberlain.safety.authorise import Allow, Decision, Deny, OperationFacts, Usage, authorise
from chamberlain.safety.grants import GrantService
from chamberlain.safety.policy import REACHES_PEOPLE, intent_hash, scope_mismatch
from chamberlain.schema.errors import ChamberlainError, ErrorCode
from chamberlain.schema.safelog import log_failure
from chamberlain.schema.tools import OUTSIDE_FIX, OUTSIDE_NOT_HERE, OperationView
from chamberlain.store.db import transaction
from chamberlain.store.migrate import stamp
from chamberlain.writes import kinds, repo
from chamberlain.writes.control import needs_reconcile, release_holds, require_operation
from chamberlain.writes.models import (
    GrantRow,
    OperationRow,
    Proposal,
    WritePolicy,
)
from chamberlain.writes.recheck import look_in_recipient_mailboxes, sender_places
from chamberlain.writes.render import (
    describe_scope,
    grant_summary,
    grant_title,
)
from chamberlain.writes.send_rules import SendRules, send_rules
from chamberlain.writes.transitions import build_receipt, move_operation

log = logging.getLogger("chamberlain.writes")

_RESERVABLE_STATES: Final = frozenset({OperationState.PROPOSED, OperationState.AUTHORISED})
"""The only states `do` may reserve from; later ones belong to the dispatching worker."""

LEASE_SECONDS: Final = 300
"""Longer than a connector deadline plus the immediate-settle budget (R5, R6)."""
SETTLE_INTERVAL_SECONDS: Final = 10
VERIFY_UPGRADE_WITHIN: Final = timedelta(hours=24)
MAIL_SETTLE_ATTEMPTS: Final = 3
MAIL_SETTLE_WINDOW_SECONDS: Final = 30
CALENDAR_SETTLE_ATTEMPTS: Final = 7
CALENDAR_SETTLE_WINDOW_SECONDS: Final = 60
_CHANGED: Final = "That operation changed."
ALLOW_DUPLICATE_REF = kinds.ALLOW_DUPLICATE_REF
"""Reserved key in the `refs` mapping given to `prepare` (board R3)."""

_PROCESS_TOKEN: list[str] = []


def process_token() -> str:
    """Identifies this process for dispatch leases: pid plus a start-time nonce (R5)."""
    if not _PROCESS_TOKEN:
        _PROCESS_TOKEN.append(f"{os.getpid()}-{secrets.token_hex(4)}")
    return _PROCESS_TOKEN[0]


def clock_pause(ctx: Context) -> Callable[[float], None]:
    """Wait on the clock: a manual clock is advanced, a real one is slept on (R6)."""
    clock = ctx.clock

    def pause(seconds: float) -> None:
        if isinstance(clock, ManualClock):
            clock.advance(seconds=seconds)
        else:
            time.sleep(seconds)

    return pause


def _stored_code(op: OperationRow) -> ErrorCode | None:
    try:
        return ErrorCode(op.error_code) if op.error_code else None
    except ValueError:
        return None


class Engine:
    """The write engine for one context. Cheap to build; holds no state beyond its worker id."""

    def __init__(
        self,
        ctx: Context,
        policy: WritePolicy | None = None,
        *,
        pause: Callable[[float], None] | None = None,
        worker: str | None = None,
        actor: str | None = None,
        only_grant: str | None = None,
    ) -> None:
        self.ctx = ctx
        self.db: sqlite3.Connection = ctx.db
        self.policy = ctx.write_policy if policy is None else policy
        self._actor = actor
        self._only_grant = only_grant
        self.pause = pause or clock_pause(ctx)
        self.worker = worker or process_token()
        self.grants = GrantService(ctx.db, ctx.clock, ctx.services.audit)
        self.audit = ctx.services.audit

    # Both the compare-and-set and its audit row commit in move_operation (W-7).
    def transition(
        self,
        op: OperationRow,
        to: OperationState,
        summary: str,
        *,
        actor: str | None = None,
        expected_lease: str | bool | None = False,
        audit_kind: str | None = None,
        **columns: str | int | None,
    ) -> OperationRow | None:
        """Leaving `uncertain` needs nobody to hold the lease, unless the caller passes the lease
        it took itself as `expected_lease` (d1 states.md). The worker id is per process, so it is
        never inferred from the row: another thread of this process may be mid-dispatch."""
        if to is OperationState.UNCERTAIN:
            columns.update(lease_owner=self.worker, lease_expires_at=self._lease_end())
        elif op.state is OperationState.UNCERTAIN:
            if expected_lease is False:
                expected_lease = None
            columns.update(lease_owner=None, lease_expires_at=None)
        if (
            to
            in (
                OperationState.FAILED_CLEAN,
                OperationState.ABANDONED,
                OperationState.SUPERSEDED,
            )
            and "receipt_json" not in columns
        ):
            columns["receipt_json"] = build_receipt(op, to, self.now())
        actor = self.actor() if actor is None else actor
        with transaction(self.db):
            moved = move_operation(
                self.db,
                self.ctx.clock,
                self.audit,
                op,
                to,
                actor=actor,
                summary=summary,
                expected_lease=expected_lease,
                audit_kind=audit_kind,
                **columns,
            )
            if moved and moved.grant and to is OperationState.CONFIRMED:
                self.grants.mark_spent(moved.grant, actor=actor)
            if moved and to in (
                OperationState.CONFIRMED,
                OperationState.ABANDONED,
                OperationState.FAILED_CLEAN,
            ):
                release_holds(self.ctx.services.artifacts, moved)
            return moved

    def _lease_end(self) -> str:
        return ts(self.ctx.clock.now() + timedelta(seconds=LEASE_SECONDS))

    def hold(self, op: OperationRow, summary: str, *, actor: str) -> OperationRow | None:
        """Take the lease of an uncertain operation nobody is working on: the reconcile lock.
        None when another worker holds it."""
        with transaction(self.db):
            if not repo.take_lease(self.db, op.handle, self.worker, self._lease_end(), self.now()):
                return None
            self.audit.append(
                actor=actor,
                kind="operation.reconciling",
                subject=op.handle,
                summary=summary,
                payload_sha256=op.intent_sha256,
            )
        return self.get(op.handle)

    def release(
        self, op: OperationRow, summary: str, *, actor: str, owner: str | None = None
    ) -> OperationRow | None:
        """Give up the lease read in `op`; the operation stays uncertain. None when that lease
        was lost, even to another thread of this process."""
        if op.lease_expires_at is None:
            return None
        with transaction(self.db):
            if not repo.release_lease(
                self.db, op.handle, owner or self.worker, ts(op.lease_expires_at), self.now()
            ):
                return None
            self.audit.append(
                actor=actor,
                kind="operation.uncertain",
                subject=op.handle,
                summary=summary,
                payload_sha256=op.intent_sha256,
            )
        return self.get(op.handle)

    def transition_required(
        self,
        op: OperationRow,
        to: OperationState,
        summary: str,
        *,
        changed: str = _CHANGED,
        actor: str | None = None,
        expected_lease: str | bool | None = False,
        audit_kind: str | None = None,
        **columns: str | int | None,
    ) -> OperationRow:
        """`transition`; a row another worker moved first raises OPERATION_ALREADY_SETTLED."""
        moved = self.transition(
            op,
            to,
            summary,
            actor=actor,
            expected_lease=expected_lease,
            audit_kind=audit_kind,
            **columns,
        )
        if moved is None:
            raise ChamberlainError(ErrorCode.OPERATION_ALREADY_SETTLED, changed)
        return moved

    # --- small helpers ------------------------------------------------------------

    def actor(self) -> str:
        return self._actor or agent_actor(self.ctx.session)

    def run(
        self,
        intent: WriteIntent,
        *,
        actor: str,
        grant: str | None = None,
        card: str | None = None,
        record_operation: Callable[[OperationRow], bool] | None = None,
    ) -> OperationRow | None:
        """Execute under the selected grant (or none, for a write that needs nobody),
        optionally recording the operation before dispatch."""
        worker = Engine(
            self.ctx,
            self.policy,
            pause=self.pause,
            worker=self.worker,
            actor=actor,
            only_grant=grant,
        )
        proposal = worker.propose_intent(intent, card=card)
        op = proposal.operation
        if op is None or op.card != card or op.grant not in (None, grant):
            return None
        if not proposal.ready and (
            record_operation is None or op.state not in MAY_HAVE_HAPPENED_STATES | TERMINAL_STATES
        ):
            return None
        if record_operation is not None and not record_operation(op):
            return None
        return worker.do(op.handle) if proposal.ready else op

    def now(self) -> str:
        return stamp(self.ctx.clock)

    def get(self, handle: str) -> OperationRow:
        return require_operation(self.db, handle)

    def located(self, op: OperationRow) -> kinds.Located:
        return kinds.Located.from_refs(op.refs())

    # --- propose ------------------------------------------------------------------

    def propose_intent(
        self,
        intent: WriteIntent,
        *,
        card: str | None = None,
        hold_for: str | None = None,
        hold_for_owner: bool = False,
    ) -> Proposal:
        """Store a complete intent and report the authority it needs (W-1, W-18, W-19).

        `hold_for` names the owner's card action a drafted send waits on (W-48): the send is
        held for the owner's confirmation in the viewer even when a standing grant covers it.
        """
        if hold_for is not None:
            card = check_hold(self.db, intent, card, hold_for)
        if hold_for_owner and not isinstance(intent, MailSend):
            raise ChamberlainError(ErrorCode.REQUEST_INVALID, "Only mail.send can be held.")
        completed, located = kinds.prepare_intent(self.ctx, intent)
        return self.propose_completed(
            completed, located, card, hold_for=hold_for, hold_for_owner=hold_for_owner
        )

    def propose_completed(
        self,
        intent: WriteIntent,
        located: kinds.Located,
        card: str | None,
        *,
        redo: OperationRow | None = None,
        hold_for: str | None = None,
        hold_for_owner: bool = False,
    ) -> Proposal:
        """One storage and duplicate-check path for fresh proposals and authorised resends."""
        refs = located.to_refs()
        sha = intent_hash(intent)
        holding = hold_for is not None or hold_for_owner
        existing = self._existing(intent, sha, card, redo)
        if existing is not None:
            if holding:
                hold_existing(self, existing, intent, hold_for)
            return self.proposal_for(existing, intent)
        handle = new_handle(HandleKind.OPERATION)
        decision = self.decide(intent, handle, sha, card, reserved=None, located=located, redo=redo)
        if holding:
            decision = Deny(ErrorCode.GRANT_REQUIRED, Requirement.HUMAN_CONFIRMATION)
        if redo is not None and isinstance(decision, Deny):
            raise ChamberlainError(
                decision.code,
                "The permission behind the first send no longer covers sending it again.",
                fix="Tell the owner it may not have gone; only they can approve it again.",
            )
        # A send the owner must approve waits for them in Needs you, as an editable draft.
        holding = holding or (isinstance(decision, Deny) and isinstance(intent, MailSend))
        if self._only_grant is not None and isinstance(decision, Deny):
            return Proposal(
                operation=None,
                grant=None,
                state=OperationState.PROPOSED,
                requirement=decision.requirement,
                ready=False,
                content_sha256=sha,
                preview="",
                truncated=False,
                origin=handle,
            )
        if isinstance(intent, MailSend):
            self.scan_before_storing(intent, handle, refs, decision)
        with transaction(self.db):
            existing = self._existing(intent, sha, card, redo)
            if existing is not None:
                if holding:
                    hold_existing(self, existing, intent, hold_for)
                return self.proposal_for(existing, intent)
            if redo is not None and self.get(redo.handle).state is not OperationState.UNCERTAIN:
                raise ChamberlainError(
                    ErrorCode.OPERATION_ALREADY_SETTLED, "The write this one replaces just changed."
                )
            if holding and repo.held_one_off(self.db, intent.source, sha) is not None:
                raise ChamberlainError(
                    ErrorCode.OPERATION_ALREADY_SETTLED,
                    "This exact draft already has a held approval. Review that send first.",
                )
            self.insert_proposal(
                intent, handle, sha, card, refs, redo_of=redo.handle if redo else None
            )
            if holding:
                propose_held(self, intent, sha, card, hold_for)
            elif (
                isinstance(decision, Deny)
                and repo.proposed_one_off(self.db, intent.source, sha) is None
            ):
                self.grants.propose_one_off(
                    source_id=intent.source,
                    intent_sha256=sha,
                    title=grant_title(intent),
                    summary=grant_summary(intent),
                    card=card,
                    actor=self.actor(),
                )
        self.hold_inputs(intent, handle)
        return self.proposal_for(
            self.get(handle), intent, decision=decision if redo is None else None
        )

    def insert_proposal(
        self,
        intent: WriteIntent,
        handle: str,
        sha: str,
        card: str | None,
        refs: Mapping[str, str],
        *,
        redo_of: str | None = None,
    ) -> None:
        """Insert and audit a proposal inside the workflow's transaction."""
        repo.insert_operation(
            self.db,
            handle=handle,
            idempotency_key=sha256_text("proposed:" + handle),
            kind=IntentKind(intent.kind),
            source_id=intent.source,
            card=card,
            session=self.ctx.session,
            intent_sha256=sha,
            intent_json=intent.model_dump_json(exclude_none=True),
            refs_json=json.dumps(dict(refs), sort_keys=True),
            at=self.now(),
            redo_of=redo_of,
        )
        suffix = f" as a resend of {redo_of}." if redo_of is not None else "."
        self.audit.append(
            actor=self.actor(),
            kind="operation.proposed",
            subject=handle,
            summary=f"{intent.kind} proposed on {intent.source}{suffix}",
            payload_sha256=sha,
        )

    def hold_inputs(self, intent: WriteIntent, handle: str) -> None:
        for attachment in attachments_of(intent):
            self.ctx.services.artifacts.add_owner(attachment.artifact, handle)

    def scan_before_storing(
        self, intent: MailSend, handle: str, refs: Mapping[str, str], decision: Decision
    ) -> None:
        """Run the connector's read-only `prepare` so its duplicate scan fails early (R3).

        Nothing is stored yet, so a conflict leaves no operation behind. The token is a
        throwaway: the real one is derived from the idempotency key when `do` reserves.
        """
        scan_refs = dict(refs)
        scan, _ = kinds.with_token(intent, sha256_text("scan:" + handle))
        if isinstance(decision, Allow) and decision.allow_duplicate:
            scan_refs[ALLOW_DUPLICATE_REF] = "1"
        try:
            kinds.port_prepare(self.ctx, scan, scan_refs)
        except ChamberlainError:
            raise
        except Exception as error:
            log_failure(log, "prepare failed while proposing a send")
            raise ChamberlainError(
                ErrorCode.SOURCE_UNAVAILABLE, "The source could not check the send."
            ) from error

    def propose_standing(self, scope: StandingScope, *, card: str | None = None) -> Proposal:
        """Ask for a standing grant. Only the viewer can activate it (G-12, G-14)."""
        if scope.outside:
            if scope.prompt is None:
                raise ChamberlainError(
                    ErrorCode.REQUEST_INVALID,
                    "A permission for outside work is a title and a prompt.",
                    fix="Give standing.prompt: the instruction the owner would confirm.",
                    field="standing.prompt",
                )
            if scope.card is not None and card is not None and card != scope.card:
                raise ChamberlainError(
                    ErrorCode.REQUEST_INVALID,
                    "A permission for outside work belongs to one card.",
                    field="card",
                )
            card = scope.card  # An unbound one outlives the card it was proposed from.
            if scope.card is not None and repo.card_state(self.db, scope.card) != "open":
                raise ChamberlainError(
                    ErrorCode.REQUEST_INVALID,
                    "That card does not exist or is closed.",
                    fix="Bind it to an open card.",
                    field="standing",
                )
        elif not scope.intent_kinds & REACHES_PEOPLE:
            raise ChamberlainError(
                ErrorCode.REQUEST_INVALID,
                "That needs no permission: only sends, invitations and answers to other people, "
                "and your own work outside these tools, do.",
                fix="Propose the write itself; it is ready to do.",
                field="standing",
            )
        else:
            for source in sorted(scope.all_sources()):
                for kind in scope.intent_kinds:
                    caps = kinds.capabilities(self.ctx, source, kind)
                    kinds.require_write(caps, kind)
                    if (
                        kind is IntentKind.CALENDAR_RESPOND
                        and caps.get(CapabilityName.CALENDAR_INVITE) is None
                    ):
                        raise kinds.unsupported_write()
        grant = self.grants.propose_standing(scope, card=card, supersedes=None, actor=self.actor())
        return Proposal(
            operation=None,
            grant=grant,
            state=grant.state,
            requirement=Requirement.HUMAN_CONFIRMATION,
            ready=False,
            content_sha256=grant.content_sha256,
            preview=describe_scope(scope),
            truncated=False,
            origin=grant.handle,
        )

    def _recorded_in_session(self, evidence: str) -> bool:
        session = self.ctx.session
        return session is not None and self.ctx.services.evidence.created_in_session(
            evidence, session
        )

    def proposal_for(
        self, op: OperationRow, intent: WriteIntent, *, decision: Decision | None = None
    ) -> Proposal:
        """The current picture for an operation that already exists."""
        if decision is None and op.state in _RESERVABLE_STATES:
            decision, _ = self._reservation_decision(op, intent)
        if not isinstance(decision, Allow):
            grant = repo.proposed_one_off(self.db, op.source_id, op.intent_sha256)
        else:
            grant = None if decision.grant is None else repo.get_grant(self.db, decision.grant)
        text, cut = kinds.describe_write(intent, self.located(op))
        ready = isinstance(decision, Allow)
        against = SendRules(None, None)
        if isinstance(intent, MailSend) and decision is not None:  # Still to be sent.
            used = grant if ready else None
            against = send_rules(self.ctx, intent, op.card, ready=ready, used=used)
        return Proposal(
            operation=op,
            grant=grant,
            state=op.state,
            requirement=decision.requirement if isinstance(decision, Deny) else Requirement.NONE,
            ready=ready,
            content_sha256=op.intent_sha256,
            preview=text,
            truncated=cut,
            origin=op.handle,
            card_rules=against.card_rules,
            permission=against.permission,
        )

    def _existing(
        self, intent: WriteIntent, sha: str, card: str | None, redo: OperationRow | None
    ) -> OperationRow | None:
        """An identical live operation, or a recent one that may not repeat (W-18, W-19)."""
        if redo is not None:
            return repo.resend_of(self.db, redo.handle)
        window = self.ctx.clock.now() - timedelta(hours=REPEAT_WINDOW_HOURS)
        repeat_ok = kinds.KINDS[intent.kind].terminal_repeat or self._repeat_allowed(intent, card)
        found = [
            op
            for op in repo.live_by_hash(self.db, intent.source, sha)
            if op.state not in TERMINAL_STATES or (op.created_at >= window and not repeat_ok)
        ]
        return found[-1] if found else None

    def _repeat_allowed(self, intent: WriteIntent, card: str | None) -> bool:
        for grant in repo.grants_in_states(self.db, (GrantState.ACTIVE,), intent.source):
            scope = grant.scope
            if scope is not None and scope.allow_repeat and not scope_mismatch(scope, intent, card):
                return True
        return False

    # --- authorisation ------------------------------------------------------------

    def _usage(
        self,
        intent: WriteIntent,
        handle: str,
        grants: list[GrantRow],
        located: kinds.Located,
        redo: OperationRow | None,
    ) -> Usage:
        now = self.ctx.clock.now()
        names = [g.handle for g in grants]
        skip: str | tuple[str, ...] = handle if redo is None else (handle, redo.handle)
        folders: frozenset[str] = frozenset()
        if isinstance(intent, MailMarkRead) and any(g.scope and g.scope.folders for g in grants):
            port = self.ctx.sources.mail_port(intent.source)
            folders = frozenset(
                port.folder_of(intent.source, located.refs[h]) for h in intent.messages
            )
        uses = repo.grant_usage(self.db, names, ts(now - timedelta(hours=24)), skip)
        return Usage(
            event_attendees=located.event_attendees,
            owner_addresses=repo.owner_addresses(self.db),
            mail_folders=folders,
            live_uses=uses.reserved_or_spent,
            recent_uses=uses.recent,
            source_sends_last_hour=repo.sends_since(
                self.db, intent.source, ts(now - timedelta(hours=1)), handle
            ),
        )

    def _grants_for(
        self, source: str, reserved: str | None, redo: OperationRow | None
    ) -> list[GrantRow]:
        pinned = redo.grant if redo is not None else reserved
        if self._only_grant is not None:
            if pinned is not None and pinned != self._only_grant:
                return []
            pinned = self._only_grant
        if pinned is None:
            return (
                []
                if redo is not None
                else repo.grants_in_states(self.db, (GrantState.ACTIVE,), source)
            )
        held = repo.get_grant(self.db, pinned)
        if held is None:
            return []
        # An expired one-off still covers the identical, unspent resend (W-38).
        if redo is not None and held.kind is GrantKind.ONE_OFF and held.state is GrantState.EXPIRED:
            held = replace(
                held,
                state=GrantState.ACTIVE,
                expires_at=self.ctx.clock.now() + timedelta(minutes=1),
            )
        return [held]

    def decide(
        self,
        intent: WriteIntent,
        handle: str,
        sha: str,
        card: str | None,
        reserved: str | None,
        located: kinds.Located,
        redo: OperationRow | None = None,
    ) -> Decision:
        grants = self._grants_for(intent.source, reserved, redo)
        pinned = self._only_grant or (reserved if redo is None else redo.grant)
        holding = None if redo is not None else repo.held_one_off(self.db, intent.source, sha)
        if holding is not None:
            # A held send waits for the owner: no standing grant may release it (W-48).
            grants = [g for g in grants if g.handle == holding.handle]
        decision = authorise(
            intent,
            OperationFacts(handle, sha, card, pinned),
            grants,
            self._usage(intent, handle, grants, located, redo),
            self.policy,
            self.ctx.clock.now(),
        )
        # Held on purpose, it waits for the click even where the send itself would need none.
        if holding is not None:
            if isinstance(decision, Deny):
                return Deny(decision.code, Requirement.HUMAN_CONFIRMATION)
            if decision.grant is None:
                return Deny(ErrorCode.GRANT_REQUIRED, Requirement.HUMAN_CONFIRMATION)
        return decision

    # --- do -----------------------------------------------------------------------

    def _reservation_decision(
        self, op: OperationRow, intent: WriteIntent
    ) -> tuple[Decision, OperationRow | None]:
        original = None
        if op.redo_of is not None and op.state is OperationState.PROPOSED:
            original = original_of(self, op)
            if original is None:
                return Deny(ErrorCode.OPERATION_ALREADY_SETTLED, Requirement.NONE), None
        decision = self.decide(
            intent, op.handle, op.intent_sha256, op.card, op.grant, self.located(op), original
        )
        return decision, original

    def do(self, handle: str) -> OperationRow:
        """Execute an authorised operation once (W-7, W-8, W-16, W-17)."""
        op = self.get(handle)
        if op.kind is IntentKind.OUTSIDE_ACTION:  # a record from before 24 December 2026
            raise ChamberlainError(
                ErrorCode.REQUEST_INVALID, OUTSIDE_NOT_HERE, fix=OUTSIDE_FIX, field="operation"
            )
        if op.state in MAY_HAVE_HAPPENED_STATES:
            self.recover()
            op = self.get(handle)
            if op.state in MAY_HAVE_HAPPENED_STATES:
                raise needs_reconcile(handle)
        if op.state in TERMINAL_STATES:
            return self.terminal_reply(op)
        intent = op.intent()
        if op.redo_of is not None and op.state is OperationState.PROPOSED:
            guard_resend(self, op.redo_of)
        op = self.reserve(op, intent)
        final = self._dispatch(op, self._prepare(op))
        if final.state in TERMINAL_STATES:
            return self.terminal_reply(final)
        raise self.uncertain(final.handle)

    @staticmethod
    def uncertain(handle: str) -> ChamberlainError:
        return ChamberlainError(
            ErrorCode.OPERATION_UNCERTAIN,
            f"Operation {handle} may have happened and could not be confirmed yet.",
        )

    def terminal_reply(self, op: OperationRow) -> OperationRow:
        """The stored outcome, with the same `ok` as the first time (W-16)."""
        if op.state is OperationState.CONFIRMED:
            return op
        if op.state is OperationState.FAILED_CLEAN:
            raise ChamberlainError(
                _stored_code(op) or ErrorCode.OPERATION_ALREADY_SETTLED,
                f"Operation {op.handle} changed nothing. Propose the write again if still wanted.",
                fix="Nothing was changed. Propose the write again if it is still wanted.",
                retryable=False,
            )
        raise ChamberlainError(ErrorCode.OPERATION_ALREADY_SETTLED)

    def reserve(self, op: OperationRow, intent: WriteIntent) -> OperationRow:
        """Authorise and reserve the grant use in one transaction (W-21)."""
        denied: ChamberlainError | None = None
        reserved: OperationRow | None = None
        with transaction(self.db):
            current = self.get(op.handle)
            if current.state not in _RESERVABLE_STATES:
                # A racing `do` may have moved it on: never touch it from here (W-17).
                if current.state in MAY_HAVE_HAPPENED_STATES:
                    raise needs_reconcile(current.handle)
                raise ChamberlainError(ErrorCode.OPERATION_ALREADY_SETTLED, _CHANGED)
            decision, original = self._reservation_decision(current, intent)
            if isinstance(decision, Deny):
                denied = ChamberlainError(decision.code)
                if current.state is not OperationState.PROPOSED:
                    self._fail_clean(current, decision.code)
            elif current.state is OperationState.PROPOSED:
                if decision.grant is None:  # no permission to share a key under: one per write
                    key = sha256_text(f"{current.handle}:{current.intent_sha256}")
                else:
                    attempt = repo.attempts_under(
                        self.db, decision.grant, current.intent_sha256, current.handle
                    )
                    seed = f"{decision.grant}:{current.intent_sha256}"
                    key = sha256_text(seed if attempt == 0 else f"{seed}:{attempt}")
                completed, token = kinds.with_token(intent, key)
                if original is not None:
                    supersede(self, original, current.handle)
                reserved = self.transition(
                    current,
                    OperationState.AUTHORISED,
                    summary="Authorised; grant use reserved.",
                    grant=decision.grant,
                    idempotency_key=key,
                    reconcile_token=token,
                    intent_json=completed.model_dump_json(exclude_none=True),
                )
            else:
                reserved = current
        if denied is not None:
            raise denied
        if reserved is None:
            raise ChamberlainError(ErrorCode.OPERATION_ALREADY_SETTLED, _CHANGED)
        if reserved.redo_of is not None:
            replaced = repo.get_operation(self.db, reserved.redo_of)
            if replaced is not None:
                release_holds(self.ctx.services.artifacts, replaced)
        return reserved

    def _fail_clean(
        self,
        op: OperationRow,
        code: ErrorCode,
        *,
        expected_lease: str | bool | None = False,
        detail: str = "",
    ) -> OperationRow | None:
        """Proven nothing happened: release the grant use (W-10, W-11).

        Once journalled only the worker holding the lease can prove that, so a caller
        without `expected_lease` is refused.
        """
        if op.state is OperationState.UNCERTAIN and not isinstance(expected_lease, str):
            raise ChamberlainError(
                ErrorCode.INTERNAL_UNEXPECTED,
                f"Operation {op.handle} may have happened and cannot be failed clean.",
            )
        return self.transition(
            op,
            OperationState.FAILED_CLEAN,
            summary=(
                f"Nothing happened ({code.value}"
                + (f": {detail[:200]}" if detail else "")
                + "); grant use released."
            ),
            expected_lease=expected_lease,
            error_code=code.value,
        )

    def _prepare(self, op: OperationRow) -> Prepared:
        """Read-only. A failure cannot have changed anything and frees the grant (W-11)."""
        intent = op.intent()
        refs = op.refs()
        grant = repo.get_grant(self.db, op.grant) if op.grant else None
        if grant is not None and grant.scope is not None and grant.scope.allow_duplicate:
            refs[ALLOW_DUPLICATE_REF] = "1"
        try:
            self._read_attachments(intent)
            prepared = kinds.port_prepare(self.ctx, intent, refs)
        except ChamberlainError as error:
            self._fail_clean(op, error.code)
            raise
        except Exception as error:
            log_failure(log, "prepare failed for %s", op.handle)
            self._fail_clean(op, ErrorCode.SOURCE_UNAVAILABLE)
            raise ChamberlainError(
                ErrorCode.SOURCE_UNAVAILABLE, "The source could not prepare the write."
            ) from error
        return prepared

    def _read_attachments(self, intent: WriteIntent) -> dict[str, bytes]:
        """Attachment bytes from the artifact store, matched by hash (W-3)."""
        payloads: dict[str, bytes] = {}
        for attachment in attachments_of(intent):
            data = self.ctx.services.artifacts.read_bytes(attachment.artifact)
            if sha256_bytes(data) != attachment.sha256:
                raise kinds.hash_mismatch()
            payloads[attachment.sha256] = data
        return payloads

    def _dispatch(self, op: OperationRow, prepared: Prepared) -> OperationRow:
        """Journal it, leased and `uncertain`, commit, then make the one mutation call (W-7, W-8).

        The journal's compare-and-set on `authorised` is the last moment to withdraw."""
        intent = op.intent()
        try:
            payloads = self._read_attachments(intent)
        except ChamberlainError as error:
            self._fail_clean(op, error.code)
            raise
        journal = self.transition_required(
            op,
            OperationState.UNCERTAIN,
            "Journalled before the one mutation call.",
            audit_kind="operation.dispatched",
            dispatched_at=self.now(),
            worker=self.worker,
            prepared_json=prepared.model_dump_json(exclude_none=True),
        )
        try:
            result = kinds.port_dispatch(
                self.ctx, intent, prepared, journal.idempotency_key, payloads
            )
        except Exception:
            log_failure(log, "dispatch raised for %s", journal.handle)
            result = DispatchResult(outcome=DispatchOutcome.UNKNOWN, detail="exception")
        return self._settle_dispatch(journal, prepared, result)

    def _settle_dispatch(
        self, journal: OperationRow, prepared: Prepared, result: DispatchResult
    ) -> OperationRow:
        """Map the connector's outcome to a state (W-10)."""
        if result.outcome is DispatchOutcome.APPLIED and result.receipt is not None:
            row = self.confirm_receipt(
                journal, result.receipt, summary="Dispatch applied.", expected_lease=self.worker
            )
            if row is None:
                return self._late_applied(journal, result.receipt)
            return self.get(row.handle)
        if result.outcome is DispatchOutcome.NOT_APPLIED:
            row = self._fail_clean(
                journal, ErrorCode.SOURCE_BUSY, expected_lease=self.worker, detail=result.detail
            )
            return row or self.get(journal.handle)
        moved = self.release(journal, "Outcome unknown; it may have happened.", actor=self.actor())
        if moved is None:
            return self.get(journal.handle)
        return self._reconcile(moved, window=self._window(moved), allow_absent=False)

    def _late_applied(self, journal: OperationRow, receipt: ProviderReceipt) -> OperationRow:
        """An `applied` that arrives after another process took over (R5).

        It is evidence, never a second dispatch: the lease is taken, as by a reconcile, and the
        operation confirmed.
        """
        current = self.get(journal.handle)
        if current.state is not OperationState.UNCERTAIN:
            return current
        with transaction(self.db):
            held = self.hold(current, "Late result recorded as evidence.", actor=self.actor())
            if held is None:
                return self.get(journal.handle)
            self.confirm_receipt(
                held,
                receipt,
                actor="system:tick",
                summary="A late applied result was recorded as reconcile evidence.",
                expected_lease=self.worker,
            )
        return self.get(journal.handle)

    # --- confirming ---------------------------------------------------------------

    def confirm_receipt(
        self,
        op: OperationRow,
        receipt: ProviderReceipt,
        summary: str,
        *,
        actor: str | None = None,
        expected_lease: str | bool | None = False,
    ) -> OperationRow | None:
        result_ref = kinds.result_ref(self.ctx, op, receipt)
        verified = receipt.verification
        if receipt.warnings:
            summary += " Warnings: " + ", ".join(receipt.warnings)
        moved = self.transition(
            op,
            OperationState.CONFIRMED,
            summary,
            actor=actor,
            expected_lease=expected_lease,
            receipt_json=build_receipt(
                op, OperationState.CONFIRMED, self.now(), provider=receipt, result_ref=result_ref
            ),
            client_verified=int(verified.client_verified),
            server_verified=int(verified.server_verified),
        )
        if moved is not None:
            kinds.after_confirmed(self.ctx, moved, moved.intent(), self.located(moved), receipt)
        return moved

    def upgrade_verification(self) -> int:
        """The tick's step: read back recent writes that are only client-verified (W-14).

        One read each, never in the owner's request. Never changes the state; a failed read
        is silent and tried again on the next tick."""
        upgraded = 0
        since = ts(self.ctx.clock.now() - VERIFY_UPGRADE_WITHIN)
        for op in repo.unverified_confirmed(self.db, since):
            try:
                prepared = Prepared.model_validate_json(op.prepared_json or "")
                reading = kinds.port_reconcile(self.ctx, op.intent(), prepared, op.idempotency_key)
            except Exception:
                log_failure(log, "verification upgrade failed for %s", op.handle)
                continue
            found = reading.receipt
            if found is None or not found.verification.server_verified:
                continue
            with transaction(self.db):
                if repo.update_operation(
                    self.db,
                    op.handle,
                    expected_state=OperationState.CONFIRMED,
                    server_verified=1,
                    updated_at=self.now(),
                ):
                    upgraded += 1
                    self.audit.append(
                        actor="system:tick",
                        kind="operation.verified",
                        subject=op.handle,
                        summary="Read back from the server; verification upgraded.",
                        payload_sha256=op.intent_sha256,
                    )
        return upgraded

    # --- reconcile ----------------------------------------------------------------

    @staticmethod
    def _window(op: OperationRow) -> tuple[int, int]:
        if kinds.KINDS[op.kind].calendar:
            return CALENDAR_SETTLE_ATTEMPTS, CALENDAR_SETTLE_WINDOW_SECONDS
        return MAIL_SETTLE_ATTEMPTS, MAIL_SETTLE_WINDOW_SECONDS

    def _reconcile_loop(
        self, op: OperationRow, intent: WriteIntent, prepared: Prepared, window: tuple[int, int]
    ) -> ReconcileResult:
        """Bounded, read-only reconciles (R6). Stops at the first `present`."""
        attempts, seconds = window
        started = self.ctx.clock.now()
        reading = ReconcileResult(status=ReconcileStatus.UNKNOWN)
        for index in range(attempts):
            reading = kinds.port_reconcile(self.ctx, intent, prepared, op.idempotency_key)
            if reading.receipt is not None:
                return reading
            elapsed = (self.ctx.clock.now() - started).total_seconds()
            if index + 1 >= attempts or elapsed + SETTLE_INTERVAL_SECONDS > seconds:
                break
            self.pause(SETTLE_INTERVAL_SECONDS)
        return reading

    def _reconcile(
        self, op: OperationRow, *, window: tuple[int, int], allow_absent: bool
    ) -> OperationRow:
        """Hold the lease, read, then `confirmed`, `failed_clean` or release it (W-8, W-12)."""
        return self.reconcile_reading(op, window=window, allow_absent=allow_absent)[0]

    def reconcile_reading(
        self,
        op: OperationRow,
        *,
        window: tuple[int, int],
        allow_absent: bool,
        actor: str | None = None,
    ) -> tuple[OperationRow, ReconcileResult | None]:
        """`_reconcile`, and what the connector said (None when no read was made)."""
        who = actor or self.actor()
        intent = op.intent()
        if op.prepared_json is None:
            return op, None
        prepared = Prepared.model_validate_json(op.prepared_json)
        held = self.hold(op, "Read-only reconcile started.", actor=who)
        if held is None:
            return self.get(op.handle), None
        reading = self._reconcile_loop(held, intent, prepared, window)
        if reading.receipt is not None:
            confirmed = self.confirm_receipt(
                held,
                reading.receipt,
                actor=who,
                summary="Reconcile found the write.",
                expected_lease=self.worker,
            )
            return (confirmed or self.get(op.handle)), reading
        if allow_absent and reading.proof and self._absence_proven(held, intent):
            absent = self.transition(
                held,
                OperationState.FAILED_CLEAN,
                actor=who,
                summary="Reconcile proved the write did not happen; grant use released.",
                expected_lease=self.worker,
            )
            return absent or self.get(op.handle), reading
        back = self.release(
            held,
            "Still uncertain after a read-only reconcile."
            + (" An exact copy is queued." if reading.status is ReconcileStatus.QUEUED else ""),
            actor=who,
        )
        return (back or self.get(op.handle)), reading

    def _absence_proven(self, op: OperationRow, intent: WriteIntent) -> bool:
        """`absent` frees the grant only with proof, capability and settled time (W-12)."""
        if op.dispatched_at is None:
            return False
        wait = max(
            timedelta(minutes=SETTLE_AFTER_MINUTES),
            timedelta(seconds=CONNECTOR_DEADLINE_SECONDS + ABSENCE_MARGIN_SECONDS),
        )
        settled = op.dispatched_at + wait
        if self.ctx.clock.now() < settled:
            return False
        try:
            capability = kinds.require_write(
                kinds.capabilities(self.ctx, intent.source, intent.kind), intent.kind
            )
        except ChamberlainError:
            return False
        return op.kind.value in capability.absence_provable

    def reconcile(
        self, handle: str, *, happened_evidence: str | None = None
    ) -> tuple[OperationRow, bool]:
        """Settle an uncertain operation by reading, never by resending (T-13, W-12)."""
        self.recover()
        before = self.get(handle)
        if before.state is not OperationState.UNCERTAIN or before.lease_owner is not None:
            return before, False  # settled, or another worker is sending or reconciling it
        if happened_evidence is not None:
            return self._settle_happened(
                before, happened_evidence, "The agent recorded evidence that it happened."
            )
        if before.rechecked_at is not None:
            after, _ = look_for_send(
                self, before, actor=self.actor(), record=True, allow_absent=True
            )
            return after, after.state is not before.state
        after = self._reconcile(before, window=(1, 0), allow_absent=True)
        return after, after.state is not before.state

    def _settle_happened(
        self, op: OperationRow, evidence: str | None, summary: str
    ) -> tuple[OperationRow, bool]:
        if evidence is not None:
            self._check_seen(evidence)
        with transaction(self.db):
            moved = self.transition_required(
                op,
                OperationState.CONFIRMED,
                summary,
                receipt_json=build_receipt(op, OperationState.CONFIRMED, self.now()),
            )
            if evidence is not None:
                self.ctx.services.evidence.link(evidence, moved.handle)
        return moved, True

    def _check_seen(self, evidence: str) -> None:
        """Evidence that it happened is something this session recorded. It frees nothing."""
        if not self._recorded_in_session(evidence):
            raise ChamberlainError(
                ErrorCode.REQUEST_INVALID,
                "Give evidence recorded in this session of what you saw.",
                field="evidence",
            )

    def recover(self) -> int:
        """Clear leases that ran out: the worker is gone; still may have happened (W-9, R5)."""
        now = self.ctx.clock.now()
        moved = 0
        for op in repo.operations_in_states(self.db, (OperationState.UNCERTAIN,)):
            if op.lease_owner is None or (
                op.lease_expires_at is not None and op.lease_expires_at > now
            ):
                continue
            row = self.release(
                op,
                "Lease expired; treated as may have happened.",
                actor="system:tick",
                owner=op.lease_owner,
            )
            moved += 1 if row is not None else 0
        return moved

    # --- views --------------------------------------------------------------------

    def _check(self, op: OperationRow) -> str | None:
        """Words for the agent only when a confirmed write is not checked (W-14)."""
        if op.state is not OperationState.CONFIRMED:
            return None
        if not op.client_verified:
            return "The client did not report this write. Read the item back before relying on it."
        if op.kind is IntentKind.MAIL_SEND and not op.server_verified:
            return (
                "Submitted, not yet seen in Sent. Say it was submitted; check Sent if it matters."
            )
        return None

    def view(self, op: OperationRow) -> OperationView:
        resent = repo.resend_of(self.db, op.handle)
        stored = op.receipt()
        return OperationView(
            handle=op.handle,
            intent_kind=op.kind,
            source=op.source_id,
            state=op.state,
            grant=op.grant,
            check=self._check(op),
            may_have_happened=op.state in MAY_HAVE_HAPPENED_STATES,
            error_code=_stored_code(op),
            result_ref=None if stored is None else stored.result_ref,
            items_ok=0 if stored is None else stored.summary.items_ok,
            items_failed=0 if stored is None else stored.summary.items_failed,
            warnings=() if stored is None else stored.warnings,
            settled_at=op.settled_at,
            recheck=recheck_text(op.recheck_result, op.recheck_json),
            redo_of=op.redo_of,
            redone_by=None if resent is None else resent.handle,
        )


# --- what a proposal, a `do` and a reconcile share with held sends and resends ------------


def check_hold(db: sqlite3.Connection, intent: WriteIntent, card: str | None, action: str) -> str:
    """The card the held send belongs to: the action's own. Refuses anything else."""
    if not isinstance(intent, MailSend):
        raise ChamberlainError(
            ErrorCode.REQUEST_INVALID,
            "Only a mail.send can wait for the owner's approval.",
            fix="Leave action out, or propose the reply as mail.send.",
            field="action",
        )
    row = repo.action_for_hold(db, action)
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
    engine: Engine,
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
    engine: Engine, op: OperationRow, intent: WriteIntent, action: str | None
) -> None:
    """The same send proposed again with an action: hold it, if it has not gone yet."""
    with transaction(engine.db):
        if engine.get(op.handle).state is not OperationState.PROPOSED:
            return
        if action is not None:
            check_hold(engine.db, intent, op.card, action)
        propose_held(engine, intent, op.intent_sha256, op.card, action)


def original_of(engine: Engine, op: OperationRow) -> OperationRow | None:
    """The still-uncertain send that a resend replaces; None once it has settled."""
    if op.redo_of is None:
        return None
    original = repo.get_operation(engine.db, op.redo_of)
    if original is None or original.state is not OperationState.UNCERTAIN:
        return None
    return original


def supersede(engine: Engine, original: OperationRow, resend: str) -> None:
    """The send ends `superseded`; its grant use passes to the resend (W-38)."""
    engine.transition_required(
        original,
        OperationState.SUPERSEDED,
        f"Done again as {resend}; the grant use passed to it.",
        changed="The send this one replaces just changed.",
        actor=engine.actor(),
    )


def guard_resend(engine: Engine, original: str) -> None:
    """One last read-only look just before a resend. Anything but `missing` stops it."""
    old = engine.get(original)
    require_uncertain(old)
    row, outcome = look_for_send(engine, old, actor=engine.actor(), record=True)
    if row.state is OperationState.CONFIRMED:
        raise ChamberlainError(
            ErrorCode.OPERATION_ALREADY_SETTLED,
            "It turned up, so it was sent. Nothing needs sending again.",
        )
    if outcome == "queued":
        raise ChamberlainError(
            ErrorCode.REQUEST_INVALID,
            "It is waiting in the mail client's Outbox. Sending again would make two.",
            fix="Tell the owner it is stuck in the Outbox; do not send it again.",
            field="redo_of",
        )
    if outcome != "missing":
        raise ChamberlainError(
            ErrorCode.SOURCE_UNAVAILABLE,
            "The mailbox could not be read just now, so it is not known to be missing.",
        )


def require_uncertain(old: OperationRow) -> None:
    if old.state is not OperationState.UNCERTAIN:
        raise ChamberlainError(
            ErrorCode.OPERATION_ALREADY_SETTLED,
            f"That write is {old.state.value}; there is nothing to do again.",
        )


def look_for_send(
    engine: Engine,
    op: OperationRow,
    *,
    actor: str,
    record: bool,
    allow_absent: bool = False,
) -> tuple[OperationRow, str | None]:
    """Read the target (a send: Sent, Outbox and Drafts, then any recipient Inbox).

    Returns the operation and `found` (settled confirmed), `queued`, `missing`, or None when
    nothing could be concluded (the read failed, or the operation is no longer uncertain).
    With `record`, a `queued` or `missing` answer is stored on the operation and audited.
    """
    before = engine.get(op.handle)
    if before.state is not OperationState.UNCERTAIN or before.intent_json is None:
        return before, None
    intent = before.intent()
    row, reading = engine.reconcile_reading(
        before, window=(1, 0), allow_absent=allow_absent, actor=actor
    )
    if row.state is OperationState.CONFIRMED:
        return row, "found"
    if row.state is not OperationState.UNCERTAIN or reading is None:
        return row, None
    if not isinstance(intent, MailSend):
        if reading.status is ReconcileStatus.ABSENT:
            if record:
                _record_recheck(engine, row, "missing", [f"the {row.kind.value} target"], actor)
            return row, "missing"
        return row, None
    looked = [sender_places(row.source_id)]
    if reading.status is ReconcileStatus.QUEUED:
        outcome = "queued"
    elif reading.status is ReconcileStatus.ABSENT:
        nearby = look_in_recipient_mailboxes(engine.ctx, row, intent)
        if nearby.receipt is not None:
            done = engine.confirm_receipt(
                row,
                nearby.receipt,
                actor=actor,
                summary="The re-check found it in a recipient's own mailbox.",
            )
            return (done or engine.get(row.handle)), "found"
        looked.extend(nearby.looked)
        outcome = "missing"
    else:
        return row, None
    if record:
        _record_recheck(engine, row, outcome, looked, actor)
    return row, outcome


def _record_recheck(
    engine: Engine, op: OperationRow, outcome: str, looked: list[str], actor: str
) -> None:
    age = engine.ctx.clock.now() - (op.dispatched_at or op.created_at)
    with transaction(engine.db):
        stored = repo.record_recheck(
            engine.db,
            op.handle,
            result=outcome,
            looked_json=json.dumps({"looked": looked}),
            at=engine.now(),
        )
        if stored:
            engine.audit.append(
                actor=actor,
                kind="operation.rechecked",
                subject=op.handle,
                summary=f"Looked again after {int(age.total_seconds() // 3600)} hours: "
                f"{outcome}. Looked in {'; '.join(looked)}.",
                payload_sha256=op.intent_sha256,
            )
