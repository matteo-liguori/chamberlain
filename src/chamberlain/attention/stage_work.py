"""`next` for a staged scheduled pass: one stage's items, leftovers, a re-ask and a roll-over.

The plan is
decided when the pass is dispatched (`runs/staging.py`). Progress is kept on the guidance ledger
under pseudo-rules (`attention/repo.py`, `STAGE_*`), so a stage needs no table of its own.

An item needs a disposition: handled (done, handed to the owner, or set aside with a reason, all
through `handled`). A stage that is asked to finish with offered items undecided lists them once;
after that they roll into the report stage. Nothing here queues a turn.
"""

import logging
from collections.abc import Callable

from chamberlain.app.context import Context, Result
from chamberlain.attention import repo, tick
from chamberlain.attention.models import EventRow
from chamberlain.attention.work import work_item
from chamberlain.domain.events import NOT_AGENT_HANDLEABLE
from chamberlain.limits import NEXT_WORK_ITEMS_MAX
from chamberlain.runs import digest, dispatch_repo
from chamberlain.runs import repo as runs_repo
from chamberlain.runs import stages as st
from chamberlain.runs.tuning import MAIL_BATCH
from chamberlain.schema.errors import ChamberlainError, ErrorCode
from chamberlain.schema.safelog import log_failure
from chamberlain.schema.tools import NextResponse
from chamberlain.store.db import transaction
from chamberlain.store.migrate import stamp

log = logging.getLogger("chamberlain.attention")

NOTE_MAX = 400
_NOT_TRACKED = st.BOOKKEEPING | {kind.value for kind in NOT_AGENT_HANDLEABLE}
"""Events nobody can give a disposition: the pass's own, and those that close with their cause."""


class StageScope:
    """The turn being worked: its plan, its entry and whether this is the stage's first call."""

    def __init__(self, plan: st.Plan, entry: st.Entry, first: bool) -> None:
        self.plan, self.entry, self.first = plan, entry, first

    @property
    def number(self) -> int:
        return self.plan.number(self.entry)


Offer = Callable[[Context, NextResponse, int, StageScope], Result]


def plan_of(ctx: Context, session: str) -> st.Plan:
    """The plan this session's dispatch carries; a session without one gets every stage."""
    attempt = dispatch_repo.started_for_session(ctx.db, session)
    return (
        st.Plan.loads(attempt.plan)
        if attempt is not None and attempt.plan
        else st.Plan.open_ended()
    )


def begin(ctx: Context, session: str, plan: st.Plan, entry: st.Entry) -> StageScope:
    with transaction(ctx.db):
        first = repo.mark_stage(ctx.db, session, repo.STAGE_BEGUN, entry.key, stamp(ctx.clock))
    return StageScope(plan, entry, first)


def _entry(ctx: Context, session: str, plan: st.Plan, stage: str) -> tuple[st.Entry, bool]:
    """The turn this call belongs to (the first of the stage not yet complete) and whether the
    stage was already complete before the call."""
    entries = plan.named(stage)
    if not entries:
        raise ChamberlainError(
            ErrorCode.REQUEST_INVALID,
            "This pass has no such stage.",
            fix="Use a stage named in your instructions: "
            + ", ".join(dict.fromkeys(e.stage for e in plan.entries))
            + ".",
            field="stage",
        )
    done = repo.stage_scopes(ctx.db, session, repo.STAGE_DONE)
    return next(((e, False) for e in entries if e.key not in done), (entries[-1], True))


def offerable(ctx: Context, session: str, scope: StageScope) -> list[EventRow]:
    """Live events this session has not been shown that belong to the turn: on its first call
    anything left from earlier stages, first, then its own stage's. Rolled-over events wait for the
    report."""
    here = st.stage_index(scope.entry.stage)
    rolled = repo.stage_scopes(ctx.db, session, repo.STAGE_ROLLED)
    left: list[EventRow] = []
    own: list[EventRow] = []
    for event in repo.candidates(ctx.db, session, 100_000):
        kind = event.kind.value
        stage = st.stage_of(kind)
        if kind == "schedule.pass_due" or (
            event.handle in rolled and scope.entry.stage != st.REPORT
        ):
            continue
        if stage == scope.entry.stage:
            own.append(event)
        elif scope.first and st.stage_index(stage) < here:
            left.append(event)
    return [*left, *own]


def _undecided(ctx: Context, session: str, scope: StageScope) -> list[EventRow]:
    entry = scope.entry
    events = [
        e
        for e in repo.stage_undecided(ctx.db, session, scope.number)
        if e.kind.value not in _NOT_TRACKED
    ]
    if entry.parts > 1 and entry.part < entry.parts:
        # The messages themselves are the work of a part; the event stays until all are decided.
        events = [e for e in events if e.kind.value != "mail.new_unmatched"]
    return events


def _shortfall(left: int, entry: st.Entry) -> int:
    """Messages shown in this session that this part was meant to decide and that still wait; the
    last part leaves none."""
    return max(0, left - max(0, entry.mail_total - entry.part * MAIL_BATCH))


def next_staged(
    ctx: Context, session: str, stage: str, limit: int, offer: Offer, *, named_by_code: bool
) -> Result:
    """One `next` call of a stage, after the request's `handled` was applied."""
    plan = plan_of(ctx, session)
    entry, was_done = _entry(ctx, session, plan, stage)
    scope = begin(ctx, session, plan, entry)
    shown = session if named_by_code else None
    lead = _digest(ctx, session, entry)
    mail = entry.stage == "mail"
    if mail and scope.first:
        # Mail shown to this session and still undecided is the work of this part too.
        with transaction(ctx.db):
            repo.reoffer_shown_mail(ctx.db, session)
            tick.refresh_mail_work(ctx)
    left = repo.shown_undecided_mail(ctx.db, session) if mail else 0
    if was_done:
        return Result(
            NextResponse(
                session=shown,
                stage=entry.stage,
                stage_complete=True,
                stage_note=st.completion_note(entry, plan)[:NOTE_MAX],
            )
        )
    if offerable(ctx, session, scope):
        return offer(
            ctx,
            NextResponse(
                session=shown,
                stage=entry.stage,
                stage_complete=False,
                stage_note=f"{left} message(s) shown to you still have no decision."
                if left
                else None,
                digest=lead,
            ),
            limit,
            scope,
        )
    undecided = _undecided(ctx, session, scope)
    short = _shortfall(left, entry) if mail else 0
    run = runs_repo.running_pass_for_session(ctx.db, session) if entry.stage == st.REPORT else None
    no_report = run is not None and runs_repo.report_kept_at(ctx.db, run) is None
    now = stamp(ctx.clock)
    note = ""
    with transaction(ctx.db):
        if undecided or short or no_report:
            if repo.mark_stage(ctx.db, session, repo.STAGE_ASKED, entry.key, now):
                return Result(
                    _ask(
                        session if named_by_code else None,
                        entry,
                        undecided,
                        short,
                        lead,
                        _report_owner(ctx, run) if run and no_report else None,
                    )
                )
            if undecided and entry.stage != st.REPORT:
                repo.roll_stage_offers(ctx.db, session, [e.handle for e in undecided], now)
                note = (
                    f"{len(undecided)} item(s) still without a decision go on to the report stage. "
                )
            elif undecided:
                note = f"{len(undecided)} item(s) stay open for the next pass. "
            if short:
                note += f"{short} message(s) still have no decision and wait for the next pass. "
            if no_report:
                note += "No report was kept, so this run ends incomplete. "
        repo.mark_stage(ctx.db, session, repo.STAGE_DONE, entry.key, now)
    return Result(
        NextResponse(
            session=shown,
            stage=entry.stage,
            stage_complete=True,
            stage_note=(note + st.completion_note(entry, plan))[:NOTE_MAX],
            digest=lead,
        )
    )


def _report_owner(ctx: Context, run: str) -> str:
    """The run the report is kept under: the daily report's first pass, else this one."""
    row = runs_repo.get_run(ctx.db, run)
    return (row.report_owner if row else None) or run


def _digest(ctx: Context, session: str, entry: st.Entry) -> str | None:
    """What the pass did, once, on the report stage's first call (A-42). Never fails the call."""
    if entry.stage != st.REPORT:
        return None
    try:
        with transaction(ctx.db):
            if not repo.mark_stage(ctx.db, session, repo.STAGE_DIGEST, entry.key, stamp(ctx.clock)):
                return None
        return digest.build(ctx, session)
    except Exception:
        log_failure(log, "building the pass digest failed")
        return None


def _ask(
    session: str | None,
    entry: st.Entry,
    undecided: list[EventRow],
    short: int,
    lead: str | None,
    unreported: str | None = None,
) -> NextResponse:
    """The one re-ask: the items with no disposition, listed again."""
    parts: list[str] = []
    if undecided:
        parts.append(
            f"{len(undecided)} offered item(s) still have no disposition. For each one, do it, "
            "hand it to the owner, or set it aside with a reason, then list it under handled."
        )
    if short:
        parts.append(
            f"{short} message(s) of this part still have no decision: find them with pending_only "
            "and decide each, or leave them for the next part."
        )
    if unreported:
        parts.append(
            "No report is kept for this pass yet. Keep it with keep {kind: artifact, owner: "
            f"{unreported}, reason, text: the report in markdown}}."
        )
    shown = undecided[:NEXT_WORK_ITEMS_MAX]
    return NextResponse(
        session=session,
        work=tuple(work_item(e) for e in shown),
        remaining=len(undecided) - len(shown),
        stage=entry.stage,
        stage_complete=False,
        stage_note=(" ".join(parts) + " Call next with this stage again when done.")[:NOTE_MAX],
        digest=lead,
    )
