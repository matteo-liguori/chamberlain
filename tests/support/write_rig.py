"""A test rig for the writes track: a store and a fault-injectable fake provider.

Used by `tests/writes/`. It builds the real audit log and write control over an
in-memory store and wraps the fake mail port so a test can crash a process,
race a takeover or script reconcile answers, all without a real mailbox.
"""

import json
import sqlite3
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast

import pytest

from chamberlain.app.context import Context, Services, SourceRouter
from chamberlain.domain.canonical import sha256_bytes
from chamberlain.domain.grants import StandingScope
from chamberlain.domain.handles import HandleKind, new_handle
from chamberlain.domain.intents import CalendarCreate, IntentKind, MailSend
from chamberlain.domain.mail import FolderRole
from chamberlain.domain.operations import (
    DispatchResult,
    Prepared,
    ReconcileResult,
)
from chamberlain.memory.artifacts import ArtifactInfo, ArtifactService, Budgets
from chamberlain.memory.evidence import EvidenceService
from chamberlain.memory.refs import RefService
from chamberlain.ports.calendar import CalendarPort
from chamberlain.ports.clock import ManualClock
from chamberlain.ports.mail import MailPort
from chamberlain.safety.approvals import confirm_grant
from chamberlain.schema.errors import ChamberlainError, ErrorCode
from chamberlain.store.db import MEMORY, connect
from chamberlain.store.migrate import migrate, stamp
from chamberlain.writes import repo
from chamberlain.writes.audit import AuditLog
from chamberlain.writes.control import Control
from chamberlain.writes.core import Engine
from chamberlain.writes.models import GrantRow, OperationRow, Proposal, WritePolicy
from chamberlain_dev.fakes import FakeProvider, Fault

_NO_ROOT = Path("unused-data-root")
MAIL = "mail:test"
CALENDAR = "calendar:test"
CALENDAR_B = "calendar:two"
"""A second calendar in the fake world: invitations from `CALENDAR` land here."""
CALENDAR_PLAIN = "calendar:plain"
"""A calendar that cannot send or answer invitations or write a series, as an Owl calendar."""
OWNER = "me@example.org"
OWNER_B = "me.two@example.org"
SESSION = "ses_testsession01"


class SimulatedCrash(BaseException):
    """The process dies here. Not an `Exception`, so nothing in the engine catches it."""


class ScriptedPort:
    """A fake port (mail or calendar) with test hooks around its write calls."""

    def __init__(self, inner: Any) -> None:
        self._inner = inner
        self.crash_in_prepare = False
        self.crash_after_dispatch = False
        self.crash_before_dispatch = False
        self.after_prepare: Callable[[], None] | None = None
        self.before_dispatch: Callable[[], None] | None = None
        self.during_dispatch: Callable[[], None] | None = None
        self.reconcile_script: list[ReconcileResult] = []
        self.reconcile_calls = 0
        self.last_refs: dict[str, str] = {}
        self.result_transform: Callable[[DispatchResult], DispatchResult] | None = None

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)

    def prepare(self, intent: Any, refs: Mapping[str, str]) -> Prepared:
        if self.crash_in_prepare:
            raise SimulatedCrash
        self.last_refs = dict(refs)
        prepared: Prepared = self._inner.prepare(intent, refs)
        if self.after_prepare is not None:
            self.after_prepare()
        return prepared

    def dispatch(
        self, prepared: Prepared, key: str, *payloads: Mapping[str, bytes]
    ) -> DispatchResult:
        if self.crash_before_dispatch:
            raise SimulatedCrash
        if self.before_dispatch is not None:
            self.before_dispatch()
        result: DispatchResult = self._inner.dispatch(prepared, key, *payloads)
        if self.during_dispatch is not None:
            self.during_dispatch()
        if self.crash_after_dispatch:
            raise SimulatedCrash
        if self.result_transform is not None:
            return self.result_transform(result)
        return result

    def reconcile(self, prepared: Prepared, key: str) -> ReconcileResult:
        self.reconcile_calls += 1
        if self.reconcile_script:
            return self.reconcile_script.pop(0)
        answer: ReconcileResult = self._inner.reconcile(prepared, key)
        return answer


ScriptedMail = ScriptedPort


@dataclass
class MemoryArtifactStore(ArtifactService):
    """Artifacts in a dictionary. `put` is the test's way in."""

    budgets: Budgets = field(default_factory=Budgets)
    blobs: dict[str, bytes] = field(default_factory=lambda: {})
    owners: dict[str, set[str]] = field(default_factory=lambda: {})

    def put(self, data: bytes, owner: str) -> str:
        handle = new_handle(HandleKind.ARTIFACT)
        self.blobs[handle] = data
        self.owners[handle] = {owner}
        return handle

    def info(self, handle: str) -> ArtifactInfo:
        data = self._get(handle)
        return ArtifactInfo(
            handle=handle,
            sha256=sha256_bytes(data),
            size=len(data),
            media_type="application/octet-stream",
            filename=None,
            live=bool(self.owners.get(handle)),
        )

    def read_bytes(self, handle: str) -> bytes:
        return self._get(handle)

    def add_owner(self, handle: str, owner: str) -> None:
        self._get(handle)
        self.owners.setdefault(handle, set()).add(owner)

    def release_owner(self, handle: str, owner: str) -> None:
        self.owners.get(handle, set()).discard(owner)

    def _get(self, handle: str) -> bytes:
        if handle not in self.blobs:
            raise ChamberlainError(ErrorCode.REQUEST_UNKNOWN_HANDLE, "No such artifact.")
        return self.blobs[handle]


@dataclass
class WriteRig:
    db: sqlite3.Connection
    clock: ManualClock
    fake: FakeProvider
    mail: ScriptedPort
    calendar: ScriptedPort
    artifacts: MemoryArtifactStore
    evidence: EvidenceService
    refs: RefService
    ctx: Context
    policy: WritePolicy
    pauses: list[float] = field(default_factory=lambda: [])

    def engine(self, *, worker: str | None = None, session: str | None = SESSION) -> Engine:
        context = replace(self.ctx, session=session)
        return Engine(context, self.policy, pause=self._pause, worker=worker or "worker-main")

    def _pause(self, seconds: float) -> None:
        self.pauses.append(seconds)
        self.clock.advance(seconds=seconds)

    def lost_send(self, fault: Fault = Fault.LOSE_BEFORE_APPLY, **kwargs: Any) -> str:
        """A send whose outcome is unknown. With `LOSE_BEFORE_APPLY` nothing was sent."""
        op = self.ready_send(**kwargs)
        self.fake.arm(fault)
        with pytest.raises(ChamberlainError) as raised:
            self.engine().do(op.handle)
        assert raised.value.code is ErrorCode.OPERATION_UNCERTAIN
        return op.handle

    def close(self) -> None:
        self.db.close()

    # --- fixtures of the world ------------------------------------------------------

    def seed_message(self, message_id: str = "<seed1@example.org>", **kwargs: Any) -> str:
        """A message in the inbox of the fake mailbox; returns its `msg_` handle."""
        locator = self.fake.mail.add_message(MAIL, internet_message_id=message_id, **kwargs)
        return self.refs.remember(HandleKind.MESSAGE, MAIL, locator, message_id)

    def own(self, source: str, address: str) -> None:
        """Declare `address` as the address of a configured source, so it counts as the owner's."""
        stored = stamp(self.clock)
        kind = source.partition(":")[0]
        self.db.execute(
            "INSERT OR REPLACE INTO sources (id, kind, connector, label, binding_json, state, "
            "created_at, updated_at) VALUES (?, ?, 'fake', '', ?, 'enabled', ?, ?)",
            (source, kind, json.dumps({"address": address}), stored, stored),
        )

    def know(self, *addresses: str) -> None:
        """Make addresses known recipients, as a human-confirmed grant would (G-15)."""
        stored = stamp(self.clock)
        handle = "grant_knownseed00"
        self.db.execute(
            "INSERT OR IGNORE INTO grants (handle, kind, state, source_id, title, requirement, "
            "content_sha256, proposed_at) VALUES (?, 'one_off', 'spent', ?, 'seed', "
            "'human_confirmation', ?, ?)",
            (handle, MAIL, "0" * 64, stored),
        )
        for address in addresses:
            repo.add_known_recipient(self.db, MAIL, address, handle, stored)

    # --- intents --------------------------------------------------------------------

    @staticmethod
    def send(
        to: tuple[str, ...] = ("friend@example.org",),
        subject: str = "Hello",
        body: str = "A short note.",
    ) -> MailSend:
        return MailSend(source=MAIL, to=to, subject=subject, body=body)

    @staticmethod
    def event(title: str = "Lunch", attendees: tuple[str, ...] = ()) -> CalendarCreate:
        return CalendarCreate.model_validate(
            {
                "source": CALENDAR,
                "event": {
                    "title": title,
                    "start": datetime(2026, 2, 1, 12, tzinfo=UTC),
                    "end": datetime(2026, 2, 1, 13, tzinfo=UTC),
                    "attendees": attendees,
                },
            }
        )

    # --- approvals ------------------------------------------------------------------

    def human_approves(self, proposal: Proposal, *, engine: Engine | None = None) -> None:
        """The person confirms in the viewer, seeing exactly the stored hash."""
        assert proposal.grant is not None
        confirm_grant(
            self.engine().ctx if engine is None else engine.ctx,
            proposal.grant.handle,
            {"content_sha256": proposal.content_sha256},
        )

    def approve(self, proposal: Proposal) -> Proposal:
        """What it takes for the proposal to go: the owner's click if it needs one (D1)."""
        assert proposal.operation is not None
        if not proposal.ready:
            self.human_approves(proposal)
        op = self.engine().get(proposal.operation.handle)
        return self.engine().proposal_for(op, op.intent())

    def standing_grant(
        self,
        recipients: tuple[str, ...] = ("friend@example.org",),
        *,
        max_per_day: int = 5,
        allow_repeat: bool = False,
        card: str | None = None,
    ) -> GrantRow:
        """A standing send grant, proposed by the agent and confirmed by the human."""
        scope = StandingScope(
            source=MAIL,
            intent_kinds=frozenset({IntentKind.MAIL_SEND}),
            title="Send to a friend",
            recipients=frozenset(recipients),
            max_per_day=max_per_day,
            allow_repeat=allow_repeat,
            card=card,
        )
        proposal = self.engine().propose_standing(scope)
        assert proposal.grant is not None
        return confirm_grant(
            self.engine().ctx,
            proposal.grant.handle,
            {"content_sha256": proposal.content_sha256},
        )

    def ready_send(self, **kwargs: Any) -> OperationRow:
        """Propose a send to a known recipient, have the owner approve it, return the ready
        operation (not yet sent: the viewer's own route would send it at once)."""
        intent = self.send(**kwargs)
        self.know(*intent.to)
        eng = self.engine()
        proposal = eng.propose_intent(intent)
        approved = self.approve(proposal)
        assert approved.ready
        assert approved.operation is not None
        return approved.operation

    # --- observations ---------------------------------------------------------------

    def sent_copies(self) -> int:
        """How many messages the fake holds in its Sent folder."""
        sent = self.fake.world.folder_by_role(MAIL, FolderRole.SENT).id
        return len([m for m in self.fake.world.mail[MAIL] if m.folder_id == sent])

    def grant_for(self, op: OperationRow) -> GrantRow:
        """The one-off grant made for an operation's exact content."""
        row = self.db.execute(
            "SELECT handle FROM grants WHERE kind = 'one_off' AND content_sha256 = ?",
            (op.intent_sha256,),
        ).fetchone()
        found = repo.get_grant(self.db, row["handle"])
        assert found is not None
        return found

    def state(self, handle: str) -> str:
        op = repo.get_operation(self.db, handle)
        assert op is not None
        return op.state.value


def make_rig(*, send_absence_provable: bool = False, policy: WritePolicy | None = None) -> WriteRig:
    clock = ManualClock()
    db = connect(MEMORY)
    migrate(db, clock)
    fake = FakeProvider(clock, send_absence_provable=send_absence_provable)
    fake.mail.add_source(MAIL)
    fake.calendar.add_source(CALENDAR, OWNER)
    fake.calendar.add_source(CALENDAR_B, OWNER_B)
    fake.calendar.add_source(
        CALENDAR_PLAIN, "plain@example.org", invitations=False, recurrence=False
    )
    mail = ScriptedPort(fake.mail)
    calendar = ScriptedPort(fake.calendar)
    artifacts = MemoryArtifactStore()
    evidence = EvidenceService(db, clock)
    refs = RefService(db, clock)
    configured_policy = policy if policy is not None else WritePolicy()
    audit = AuditLog(db, clock)
    control = Control(db, clock, audit, artifacts)
    ctx = Context(
        db=db,
        clock=clock,
        data_root=_NO_ROOT,
        sources=SourceRouter(
            mail={MAIL: cast(MailPort, mail)},
            calendar={
                CALENDAR: cast(CalendarPort, calendar),
                CALENDAR_B: cast(CalendarPort, fake.calendar),
                CALENDAR_PLAIN: cast(CalendarPort, fake.calendar),
            },
        ),
        services=Services(
            audit=audit, artifacts=artifacts, evidence=evidence, refs=refs, writes=control
        ),
        write_policy=configured_policy,
        session=SESSION,
    )
    return WriteRig(
        db, clock, fake, mail, calendar, artifacts, evidence, refs, ctx, configured_policy
    )
