"""Mark received mail read only after the scheduled pass that decided it keeps its report."""

import logging
from collections import defaultdict

from chamberlain.app.context import Context
from chamberlain.attention import repo as mail_repo
from chamberlain.attention.repo import ReportRead
from chamberlain.domain.grants import GrantState
from chamberlain.domain.intents import MailMarkRead
from chamberlain.domain.operations import MAY_HAVE_HAPPENED_STATES, TERMINAL_STATES, OperationState
from chamberlain.limits import MARK_READ_MAX
from chamberlain.schema.safelog import log_failure
from chamberlain.store.db import transaction
from chamberlain.store.migrate import stamp
from chamberlain.writes import read_state, repo
from chamberlain.writes.core import Engine
from chamberlain.writes.models import OperationRow

log = logging.getLogger("chamberlain.runs")


def stage_report_reads(ctx: Context, run: str, session: str) -> None:
    """Save what the pass had decided, in the same transaction as its report."""
    if read_state.options(ctx.db).reporting_marks_read:
        mail_repo.stage_report_reads(ctx.db, run, session)


def _finish(ctx: Context, rows: list[ReportRead], operation: OperationRow | None = None) -> None:
    """A terminal operation settles the batch. Stamp only its confirmed successful items."""
    if operation is not None and operation.state not in TERMINAL_STATES:
        return
    receipt = (
        operation.receipt()
        if operation is not None and operation.state is OperationState.CONFIRMED
        else None
    )
    marked: set[str] = {
        item.locator for item in (() if receipt is None else receipt.items) if item.ok
    }
    refs = operation.refs() if operation is not None and marked else {}
    now = stamp(ctx.clock)
    with transaction(ctx.db):
        for row in rows:
            mail_repo.finish_report_read(
                ctx.db,
                row.seq,
                operation.handle if operation is not None else row.operation,
                now if refs.get(row.handle) in marked else None,
            )


def _resume(
    ctx: Context, engine: Engine, rows: list[ReportRead], handle: str, enabled: bool
) -> None:
    op = repo.get_operation(ctx.db, handle)
    if op is None or op.state in TERMINAL_STATES:
        _finish(ctx, rows, op)
        return
    if op.state in MAY_HAVE_HAPPENED_STATES:
        op, _ = engine.reconcile(handle)
    elif not enabled:
        _finish(ctx, rows)
        return
    elif op.state is OperationState.PROPOSED:
        intent = op.intent()
        assert isinstance(intent, MailMarkRead)
        grant = read_state.active_grant(ctx, intent)
        if grant is None:
            _finish(ctx, rows)
            return
        op = Engine(ctx, actor=read_state.ACTOR, only_grant=grant.handle).do(handle)
    else:
        op = engine.do(handle)
    _finish(ctx, rows, op)


def _batches(ctx: Context, source: str, rows: list[ReportRead]) -> list[list[ReportRead]]:
    candidates = repo.grants_in_states(ctx.db, (GrantState.ACTIVE,), source)
    if not any(g.scope and g.scope.allow_mark_read and g.scope.folders for g in candidates):
        return [rows]
    # Folder-scoped permissions can cover neighbouring folders separately.
    by_folder: dict[str, list[ReportRead]] = defaultdict(list)
    port = ctx.sources.mail_port(source)
    for row in rows:
        try:
            folder = port.folder_of(source, ctx.services.refs.locate(row.handle)[1])
            by_folder[folder].append(row)
        except Exception:
            log_failure(log, "locating reported mail for a scoped read grant failed")
    return list(by_folder.values())


def _dispatch(ctx: Context, engine: Engine, source: str, rows: list[ReportRead]) -> None:
    intent = MailMarkRead(source=source, messages=tuple(row.handle for row in rows))
    grant = read_state.active_grant(ctx, intent)
    if grant is None:
        read_state.propose_missing(
            ctx.db, ctx.clock, ctx.services.audit, [source], policy=ctx.write_policy
        )
        _finish(ctx, rows)
        return
    seqs = [row.seq for row in rows]
    op = engine.run(
        intent,
        actor=read_state.ACTOR,
        grant=grant.handle,
        record_operation=lambda op: mail_repo.link_report_reads(ctx.db, seqs, op.handle),
    )
    if op is not None:
        _finish(ctx, rows, op)


def finish_report_reads(ctx: Context) -> None:
    """Run pending work even if an earlier tick died after marking a pass finished."""
    linked: dict[str, list[ReportRead]] = defaultdict(list)
    unlinked: dict[str, list[ReportRead]] = defaultdict(list)
    for row in mail_repo.pending_report_reads(ctx.db):
        if row.operation is None:
            unlinked[row.source].append(row)
        else:
            linked[row.operation].append(row)

    enabled = read_state.options(ctx.db).reporting_marks_read
    engine = Engine(ctx, actor=read_state.ACTOR)
    for handle, rows in linked.items():
        try:
            _resume(ctx, engine, rows, handle, enabled)
        except Exception:
            log_failure(log, "recovering a report read operation failed")

    for source, rows in unlinked.items():
        if not enabled:
            _finish(ctx, rows)
            continue
        try:
            batches = _batches(ctx, source, rows)
        except Exception:
            log_failure(log, "grouping reported mail failed")
            continue
        for batch in batches:
            for start in range(0, len(batch), MARK_READ_MAX):
                try:
                    _dispatch(ctx, engine, source, batch[start : start + MARK_READ_MAX])
                except Exception:
                    log_failure(log, "marking reported mail read failed")
