"""What the tick does for writes: recovery, grant timers, deleting old records, audit pruning.

Attention's tick calls `maintain(ctx)`; it never raises into a tool call.
"""

import json
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta

from chamberlain.app.context import Context
from chamberlain.domain.intents import IntentKind
from chamberlain.domain.testmark import DELIVERY_MARK
from chamberlain.domain.timefmt import ts
from chamberlain.limits import AUDIT_DAYS, UNCERTAIN_ABANDON_DAYS
from chamberlain.store.db import transaction
from chamberlain.writes import repo, resend, tool_calls
from chamberlain.writes.audit import AuditLog, prune
from chamberlain.writes.core import Engine
from chamberlain.writes.models import WritePolicy


@dataclass(frozen=True)
class MaintenanceReport:
    recovered: int = 0
    grants_changed: int = 0
    records_deleted: int = 0
    audit_pruned: int = 0
    abandoned: int = 0
    rechecked: int = 0


def delete_old_records(ctx: Context, now: datetime | None = None) -> int:
    """Delete finished operations, then ended grants, `AUDIT_DAYS` after they ended (W-25, G-2)."""
    cutoff = ts((now or ctx.clock.now()) - timedelta(days=AUDIT_DAYS))
    with transaction(ctx.db):
        deleted = repo.delete_finished_operations(ctx.db, cutoff)
        return deleted + repo.delete_ended_grants(ctx.db, cutoff)


def abandon_stale(engine: Engine) -> int:
    """Close unsettled operations nobody can resend after 14 days. Frees nothing.

    A mail send the harness holds the text of is never closed this way (W-40)."""
    cutoff = ts(engine.ctx.clock.now() - timedelta(days=UNCERTAIN_ABANDON_DAYS))
    closed = 0
    for op in repo.stale_uncertain(engine.db, cutoff):
        closed += 1 if resend.abandon(engine, op) is not None else 0
    # Mailbox upkeep and the delivery check's own message to the owner's address have nothing
    # left to decide after a day: keeping them open only repeats a warning.
    day_ago = ts(engine.ctx.clock.now() - timedelta(days=1))
    for op in repo.stale_uncertain_mail(engine.db, day_ago):
        if op.kind is not IntentKind.MAIL_SEND:
            why = "Mailbox upkeep, still unclear; closed after a day. It may have happened."
        elif DELIVERY_MARK in str(json.loads(op.intent_json or "{}").get("subject", "")):
            why = "A delivery check to the owner's own address is never resent; closed after a day."
        else:
            continue
        closed += 1 if resend.abandon(engine, op, why) is not None else 0
    return closed


def maintain(ctx: Context, policy: WritePolicy | None = None) -> MaintenanceReport:
    """One pass: crash recovery, grant timers, old records, then the audit window."""
    engine = Engine(ctx, policy)
    recovered = engine.recover()
    rechecked = resend.recheck_sends(engine)
    engine.upgrade_verification()
    changed = engine.grants.sweep()
    abandoned = abandon_stale(engine)
    deleted = delete_old_records(ctx)
    pruned = prune(ctx.db, ctx.clock, AuditLog(ctx.db, ctx.clock))
    with transaction(ctx.db):
        tool_calls.prune(ctx.db, ctx.clock)
    return MaintenanceReport(recovered, changed, deleted, pruned, abandoned, rechecked)


def recover_operations(ctx: Context) -> None:
    """The tick's crash-recovery step (W-9): expired leases become `uncertain`."""
    Engine(ctx).recover()


def grant_timers(ctx: Context, now: datetime) -> int:
    """Grant timers (G-8, G-9) for the sweeper's `compactors` seam."""
    return Engine(ctx).grants.sweep()


COMPACTORS: list[tuple[str, Callable[[Context, datetime], int]]] = [
    ("write_records_deleted", delete_old_records),
    ("grants_changed", grant_timers),
]
"""Pass to `memory.sweeper.sweep(..., compactors=COMPACTORS)`; each applies writes' own rules."""
