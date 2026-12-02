"""Record connector writes and read back their synthetic receipts in a rehearsal."""

import json
import sqlite3
from typing import TypedDict, cast

from chamberlain.domain.intents import (
    CalendarCreate,
    CalendarDelete,
    CalendarRespond,
    CalendarUpdate,
    MailDraftDiscard,
    MailDraftSave,
    MailDraftUpdate,
    MailMarkRead,
    MailMove,
    MailSend,
    MailTrash,
    OutsideAction,
    WriteIntent,
)
from chamberlain.domain.operations import (
    DispatchOutcome,
    DispatchResult,
    ItemResult,
    ProviderReceipt,
    ReconcileResult,
    ReconcileStatus,
    Verification,
)
from chamberlain.schema.errors import ChamberlainError, ErrorCode
from chamberlain.store.db import insert_if_absent
from chamberlain.writes.models import OperationRow


class _Summary(TypedDict):
    summary: str
    count: int
    recipients: list[str]


class RehearsalIntent(_Summary):
    operation: str
    kind: str
    source: str
    at: str


def refuse_outside() -> ChamberlainError:
    return ChamberlainError(
        ErrorCode.CAPABILITY_UNSUPPORTED,
        "Rehearsals cannot authorise outside actions.",
        fix="Describe the intended action in the rehearsal report.",
        detail="rehearsal",
    )


def _summary(intent: WriteIntent) -> _Summary:
    recipients: list[str] = []
    count = 1
    if isinstance(intent, MailSend):
        recipients = list(dict.fromkeys((*intent.to, *intent.cc, *intent.bcc)))
        words = f"send '{intent.subject}' to {', '.join(recipients)}"
    elif isinstance(intent, MailDraftSave):
        words = f"save draft '{intent.subject}'"
    elif isinstance(intent, MailDraftUpdate):
        words = f"update draft '{intent.subject}'"
    elif isinstance(intent, MailDraftDiscard):
        words = f"discard draft {intent.draft}"
    elif isinstance(intent, MailMove | MailTrash | MailMarkRead):
        count = len(intent.messages)
        messages = f"{count} message" + ("s" if count != 1 else "")
        if isinstance(intent, MailMove):
            words = f"file {messages} in {intent.to_folder}"
            if intent.mark_read:
                words += " and mark them read"
        elif isinstance(intent, MailTrash):
            words = f"move {messages} to Trash"
        else:
            words = f"mark {messages} {'read' if intent.read else 'unread'}"
    elif isinstance(intent, CalendarCreate | CalendarUpdate):
        verb = "create" if isinstance(intent, CalendarCreate) else "update"
        words = f"{verb} calendar event '{intent.event.title}'"
    elif isinstance(intent, CalendarDelete):
        words = f"delete calendar event {intent.event_ref}"
    elif isinstance(intent, CalendarRespond):
        answer = {"accepted": "accept", "declined": "decline", "tentative": "tentatively accept"}
        words = f"{answer[intent.response]} calendar invitation from {intent.organiser}"
    else:
        raise refuse_outside()
    return {"summary": "Would " + " ".join(words.split()), "count": count, "recipients": recipients}


def _receipt(op: OperationRow, intent: WriteIntent) -> ProviderReceipt:
    refs = op.refs()
    locator = None
    items: tuple[ItemResult, ...] = ()
    if isinstance(intent, MailDraftSave | CalendarCreate):
        locator = f"rehearsal:{op.handle}"
    elif isinstance(intent, MailDraftUpdate):
        locator = refs[intent.draft]
    elif isinstance(intent, CalendarUpdate | CalendarRespond):
        locator = refs[intent.event_ref]
    elif isinstance(intent, MailMove | MailTrash | MailMarkRead):
        # Keep the original locators usable for real reads. Nothing moved in the mailbox.
        items = tuple(ItemResult(locator=refs[handle], ok=True) for handle in intent.messages)
    return ProviderReceipt(
        locator=locator,
        verification=Verification(client_verified=True),
        items=items,
        warnings=("rehearsal",),
    )


def record(
    db: sqlite3.Connection, op: OperationRow, intent: WriteIntent, at: str
) -> DispatchResult:
    """Journal the simulation in the transaction that records the dispatch state."""
    if isinstance(intent, OutsideAction):
        raise refuse_outside()
    result = _receipt(op, intent)
    insert_if_absent(
        db,
        "rehearsal_writes",
        {
            "operation": op.handle,
            "kind": op.kind,
            "source": op.source_id,
            "summary_json": json.dumps(_summary(intent)),
            "receipt_json": result.model_dump_json(),
            "at": at,
        },
        key=("operation",),
    )
    return DispatchResult(outcome=DispatchOutcome.APPLIED, receipt=_stored_receipt(db, op.handle))


def _stored_receipt(db: sqlite3.Connection, operation: str) -> ProviderReceipt | None:
    row = db.execute(
        "SELECT receipt_json FROM rehearsal_writes WHERE operation = ?", (operation,)
    ).fetchone()
    return None if row is None else ProviderReceipt.model_validate_json(row["receipt_json"])


def reconcile(db: sqlite3.Connection, operation: str) -> ReconcileResult:
    receipt = _stored_receipt(db, operation)
    if receipt is None:
        return ReconcileResult(status=ReconcileStatus.UNKNOWN)
    return ReconcileResult(status=ReconcileStatus.PRESENT, receipt=receipt)


def list_intents(db: sqlite3.Connection) -> list[RehearsalIntent]:
    rows = db.execute(
        "SELECT operation, kind, source, summary_json, at FROM rehearsal_writes ORDER BY id"
    )
    return [
        RehearsalIntent(
            **cast(_Summary, json.loads(row["summary_json"])),
            operation=row["operation"],
            kind=row["kind"],
            source=row["source"],
            at=row["at"],
        )
        for row in rows
    ]
