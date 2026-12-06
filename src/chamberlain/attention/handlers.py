"""Tool handlers of the attention track: start, next, guide.

Contract: docs/contracts/07-attention.md and 02-tools.md. `app/wiring.py` reads the names below;
this track fills them and never edits the app package.
"""

import base64
import binascii
import logging
from collections import Counter
from collections.abc import Sequence
from dataclasses import replace
from typing import Literal

from chamberlain import codeprint
from chamberlain.app.context import Context, DoctorCheckFn, Handler, Hooks, Result
from chamberlain.attention import inbox, older, repo, sessions, stage_work, sync, tick, triage
from chamberlain.attention.collect import source_healths
from chamberlain.attention.hooks import HOOKS as _HOOKS
from chamberlain.attention.models import EventRow
from chamberlain.attention.overrides import apply_overrides, effective_rules
from chamberlain.attention.rules import load_rules, rule_problems
from chamberlain.attention.sent_copies import sent_copy_checks
from chamberlain.attention.tuning import GUIDE_PAGE
from chamberlain.attention.work import work_item
from chamberlain.domain.capabilities import HealthState
from chamberlain.domain.events import EventKind
from chamberlain.domain.timefmt import parse
from chamberlain.limits import FIX_MAX, MAX_REPLY_CHARS, START_WORK_ITEMS, SUMMARY_MAX
from chamberlain.memory import facts
from chamberlain.memory.repo import cards_for_ref
from chamberlain.runs import dispatch as pass_dispatch
from chamberlain.runs import dispatch_repo, report_repo
from chamberlain.runs import notes as owner_notes
from chamberlain.runs import plan as runs_plan
from chamberlain.runs import repo as runs_repo
from chamberlain.runs.stages import Plan
from chamberlain.schema.base import ToolName
from chamberlain.schema.envelope import Coverage, ok_reply
from chamberlain.schema.errors import ChamberlainError, ErrorCode
from chamberlain.schema.safelog import log_failure
from chamberlain.schema.tools import (
    OWNER_ASKS_MAX,
    CheckResult,
    DoctorCheck,
    GuideRequest,
    GuideResponse,
    GuideRule,
    NextRequest,
    NextResponse,
    OwnerAsk,
    SourceStatus,
    StartRequest,
    StartResponse,
    WorkItem,
)
from chamberlain.store.db import transaction
from chamberlain.store.migrate import stamp

SourceKind = Literal["mail", "calendar", "contacts"]

log = logging.getLogger("chamberlain.attention")

_SETUP_GUIDE = GuideRule(
    id="setup.agent",
    version=1,
    title="Set up a new installation",
    text="Follow docs/setup-agent.md. Choose the providers with the user and resume from setup "
    "status. Leave credential entry and consent to the user.",
)


def _without_repeated_why(work: tuple[WorkItem, ...]) -> tuple[WorkItem, ...]:
    """An item whose `next.why` equals the previous item's drops it; the first one keeps it."""
    out: list[WorkItem] = []
    last: str | None = None
    for item in work:
        why = item.next.why
        if why is not None and why == last:
            item = item.model_copy(update={"next": item.next.model_copy(update={"why": None})})
        last = why
        out.append(item)
    return tuple(out)


def _has_unmatched_mail(events: Sequence[EventRow]) -> bool:
    return any(e.kind is EventKind.MAIL_NEW_UNMATCHED for e in events)


def _offer(
    ctx: Context,
    response: StartResponse | NextResponse,
    limit: int,
    *,
    full_index: bool = False,
    stage: stage_work.StageScope | None = None,
) -> Result:
    """Fit the work and triage index before marking the offered events delivered (A-9).

    In a stage (`stage`) only that turn's items are offered and counted, and what is offered is
    remembered under the stage so that a later call can ask about what was left undecided."""
    session = ctx.session
    assert session is not None
    tick.refresh_action_work(ctx)
    if stage is None:
        events = repo.candidates(ctx.db, session, limit)
        total = repo.count_candidates(ctx.db, session)
    else:
        everything = stage_work.offerable(ctx, session, stage)
        events, total = everything[:limit], len(everything)
    start_reply = isinstance(response, StartResponse)
    more_field = "more_work" if start_reply else "remaining"
    wants_index = _has_unmatched_mail(events) and not repo.has_delivered_mail(ctx.db, session)
    rules = effective_rules(ctx) if wants_index else ()
    snapshot = triage.gather(ctx, rules) if wants_index else None
    if snapshot is not None and not full_index:
        snapshot = triage.unchanged_since(ctx, session, snapshot)
    with transaction(ctx.db):
        for count in range(len(events), -1, -1):
            offered = events[:count]
            work = _without_repeated_why(tuple(work_item(event) for event in offered))
            data = response.model_copy(update={"work": work, more_field: max(0, total - count)})
            steps = ()  # each work item carries its own `next`; the envelope repeats none
            if snapshot is not None and _has_unmatched_mail(offered):
                kinds = {e.kind.value for e in offered}
                page = triage.first_page(
                    ctx,
                    data,
                    steps,
                    snapshot,
                    triage.reserve(rules, "start" if start_reply else "next", kinds),
                )
                if page is None:
                    continue
                result = page
            else:
                if ok_reply(data, next_steps=steps).size() > MAX_REPLY_CHARS:
                    continue
                result = Result(data, next=steps)
            inbox.deliver(ctx.db, ctx.clock, session, offered)
            if stage is not None:
                repo.record_stage_offers(
                    ctx.db, session, stage.number, [e.handle for e in offered], stamp(ctx.clock)
                )
            if (
                snapshot is not None
                and _has_unmatched_mail(offered)
                and result.coverage is not None
                and result.coverage.complete
            ):
                triage.record_index(ctx, session, snapshot)
            return result
    raise ChamberlainError(ErrorCode.REPLY_TOO_LARGE, "The work reply was too large to return.")


def _kind(source: str) -> SourceKind:
    role = source.split(":", 1)[0]
    return "mail" if role == "mail" else "calendar" if role == "calendar" else "contacts"


def _capabilities(ctx: Context, source: str) -> tuple[SourceKind, list[str]]:
    kind = _kind(source)
    try:
        return kind, ctx.sources.port(source).capabilities(source).names()
    except Exception:
        return kind, []


def _sources(
    ctx: Context, *, capabilities: bool
) -> tuple[tuple[SourceStatus, ...], dict[str, tuple[str, ...]] | None]:
    """Each source's id, kind and state, and its kind's capabilities once.

    A source whose capabilities differ from the most common list of its kind carries its own.
    A source that needs sign-in carries the fix to give the owner."""
    rows: list[tuple[SourceStatus, tuple[str, ...]]] = []
    sources = ctx.sources.daily_source_ids()
    healths = source_healths(ctx, sources)
    for source in sources:
        health = healths[source]
        state = HealthState.UNAVAILABLE if health is None else health.state
        fix = None if health is None else health.fix
        kind, names = _capabilities(ctx, source) if capabilities else (_kind(source), [])
        rows.append((SourceStatus(id=source, kind=kind, state=state, fix=fix), tuple(names)))
    if not capabilities:
        return tuple(status for status, _ in rows), None
    shared: dict[str, tuple[str, ...]] = {}
    for kind in {status.kind for status, _ in rows}:
        lists = [names for status, names in rows if status.kind == kind]
        shared[kind] = max(lists, key=lists.count)
    found = tuple(
        status.model_copy(update={"capabilities": None if names == shared[status.kind] else names})
        for status, names in rows
    )
    return found, shared


def start(ctx: Context, request: StartRequest) -> Result:
    # The agent is about to read mail: folders last synced too long ago are synced first (A-24).
    sync.ensure_all_fresh(ctx)
    zone = pass_dispatch.session_zone(ctx, request.resume) if request.resume is not None else None
    freeze = None
    with transaction(ctx.db):
        if request.scheduled_dispatch is None:
            pass_dispatch.guard_start(ctx, request)
        dispatch = (
            pass_dispatch.validate_start(ctx, request.scheduled_dispatch, request.scheduled_day)
            if request.scheduled_dispatch is not None
            else None
        )
        row = sessions.start(
            ctx.db,
            ctx.clock,
            agent=request.agent or "",
            purpose=request.purpose,
            resume=request.resume,
            zone=zone,
        )
        if dispatch is not None:
            run, attempt = dispatch
            freeze = runs_plan.attach_dispatch(ctx, run, attempt, row.handle, row.started_at)
        if row.purpose == "scheduled":
            tick.refresh_pass_work(ctx)  # also a resumed pass: each start is a new look (A-3)
    if freeze is not None:
        runs_plan.freeze_legacy(ctx, freeze)
    if row.purpose == "scheduled" and row.handle != request.resume:
        try:
            runs_plan.plan_runs(ctx)
        except Exception:
            log_failure(log, "attaching the scheduled pass at start failed")
    if row.purpose == "scheduled":
        tick.refresh_upkeep_work(ctx, resumed=row.handle == request.resume)
    housekeeping = _on_start(ctx, request.agent or "")
    asks = report_repo.waiting_for_owner(ctx.db, stamp(ctx.clock))
    live = None if request.purpose == "scheduled" else runs_repo.live_run(ctx.db)
    sources, shared_capabilities = _sources(ctx, capabilities=row.handle != request.resume)
    response = StartResponse(
        session=row.handle,
        now=ctx.clock.now(),
        sources=sources,
        capabilities=shared_capabilities,
        housekeeping=housekeeping,
        waiting_for_you=tuple(
            OwnerAsk(action=a.action, card=a.card, title=a.title, since=parse(a.since))
            for a in asks[:OWNER_ASKS_MAX]
        )
        or None,
        waiting_more=max(0, len(asks) - OWNER_ASKS_MAX),
        facts=facts.start_line(ctx.db),
        restart_needed=codeprint.agent_restart_note(ctx.agent),
        live_report=None if live is None else live.handle,
        live_report_text=None
        if live is None
        else _newest(runs_repo.report_handles(ctx.db, live.handle)),
    )
    here = replace(ctx, session=row.handle)
    return _offer(
        here,
        response,
        START_WORK_ITEMS,
        full_index=request.full_index,
        stage=_first_stage(here, request),
    )


def _first_stage(ctx: Context, request: StartRequest) -> stage_work.StageScope | None:
    """A pass dispatched with a plan begins with its first stage, so `start` offers only that."""
    assert ctx.session is not None
    attempt = (
        None
        if request.scheduled_dispatch is None
        else dispatch_repo.find(ctx.db, request.scheduled_dispatch)
    )
    if attempt is None or not attempt.plan:
        return None
    plan = Plan.loads(attempt.plan)
    return stage_work.begin(ctx, ctx.session, plan, plan.entries[0])


def _newest(handles: list[str]) -> str | None:
    return handles[-1] if handles else None


def _on_start(ctx: Context, agent: str) -> tuple[str, ...]:
    """Other tracks' start steps (the owner's mail clean-up); a failure never fails `start`."""
    lines: list[str] = []
    for step in ctx.tick_steps.on_start:
        try:
            lines += step(ctx, agent)
        except Exception:
            log_failure(log, "start step %s failed", getattr(step, "__name__", "step"))
    return tuple(line[:SUMMARY_MAX] for line in lines[:10])


def next_work(ctx: Context, request: NextRequest) -> Result:
    session = ctx.session
    if session is None:
        raise ChamberlainError(ErrorCode.SESSION_REQUIRED, "This tool needs a session.")
    row = repo.get_session(ctx.db, session)
    if (
        row is not None
        and row.purpose == "scheduled"
        and sessions.is_stale_scheduled(row, ctx.clock, pass_dispatch.session_zone(ctx, row.handle))
    ):
        raise sessions.stop_error()
    page = None
    if request.cursor is not None:
        page = triage.continue_page(ctx, request.cursor, repo.count_candidates(ctx.db, session))
    elif request.full_index:
        page = triage.first_page(
            ctx,
            NextResponse(remaining=repo.count_candidates(ctx.db, session)),
            (),
            triage.gather(ctx, effective_rules(ctx)),
        )
    if request.handled or request.older_mail or request.mail_decisions:
        with transaction(ctx.db):
            _record_mail_decisions(ctx, request, session)
            actor = f"agent:{session}"
            for event in older.next_with_answers(
                ctx, request.handled, request.older_mail, actor=actor
            ):
                if (
                    event.kind is EventKind.USER_NOTE
                    and event.subject is not None
                    and event.attrs.note_id is not None
                ):
                    owner_notes.acknowledge_card_note(
                        ctx, event.attrs.note_id, event.subject, actor=actor
                    )
            if request.mail_decisions:
                tick.refresh_mail_work(ctx)
    if page is None and request.stage is not None:
        return stage_work.next_staged(
            ctx,
            session,
            request.stage,
            request.limit,
            lambda c, response, limit, scope: _offer(c, response, limit, stage=scope),
            named_by_code=request.scheduled_dispatch is not None,
        )
    return (
        page
        if page is not None
        else _offer(ctx, NextResponse(), request.limit, full_index=request.full_index)
    )


def _record_mail_decisions(ctx: Context, request: NextRequest, session: str) -> None:
    decided = set[int]()
    for decision in request.mail_decisions:
        row = repo.mail_decision_row(ctx.db, decision.message)
        if row is None:
            raise ChamberlainError(
                ErrorCode.REQUEST_UNKNOWN_HANDLE,
                "That message is not known to mail triage.",
                fix="Use the message handle from a triage search.",
                field="mail_decisions",
            )
        seq = int(row["seq"])
        if seq in decided:
            raise ChamberlainError(
                ErrorCode.REQUEST_INVALID,
                "Give a message just one decision at a time.",
                field="mail_decisions",
            )
        if decision.card is not None and decision.card not in cards_for_ref(
            ctx.db, decision.message
        ):
            raise ChamberlainError(
                ErrorCode.REQUEST_INVALID,
                "The message is not linked to that card.",
                fix="Use card link to record the link first.",
                field="mail_decisions",
            )
        decided.add(seq)
        repo.save_mail_decision(ctx.db, seq, decision.disposition, stamp(ctx.clock), session)


def _encode(offset: int) -> str:
    return base64.urlsafe_b64encode(f"g{offset}".encode()).decode()


def _decode(cursor: str | None) -> int:
    if cursor is None:
        return 0
    try:
        raw = base64.urlsafe_b64decode(cursor.encode()).decode()
        if raw.startswith("g") and raw[1:].isdigit():
            return int(raw[1:])
    except (binascii.Error, UnicodeDecodeError):
        pass
    raise ChamberlainError(
        ErrorCode.REQUEST_BAD_CURSOR,
        "That page cursor is not valid.",
        fix="Call guide again without a cursor.",
    )


def guide(ctx: Context, request: GuideRequest) -> Result:
    rules = (*effective_rules(ctx), _SETUP_GUIDE)
    if request.id is not None:
        found = next((r for r in rules if r.id == request.id), None)
        if found is None:
            raise ChamberlainError(
                ErrorCode.REQUEST_UNKNOWN_HANDLE,
                "There is no such guidance rule.",
                fix="Call guide without an id to list the rules.",
            )
        if ctx.session is not None and repo.get_session(ctx.db, ctx.session) is not None:
            repo.record_delivery(
                ctx.db, ctx.session, found.id, found.version, "session", stamp(ctx.clock)
            )
        item = GuideRule(id=found.id, version=found.version, title=found.title, text=found.text)
        return Result(GuideResponse(rules=(item,)))
    start_at = _decode(request.cursor)
    page = rules[start_at : start_at + GUIDE_PAGE]
    more = start_at + GUIDE_PAGE < len(rules)
    items = tuple(GuideRule(id=r.id, version=r.version, title=r.title) for r in page)
    coverage = Coverage(
        complete=not more,
        returned=len(items),
        total=len(rules),
        cursor=_encode(start_at + GUIDE_PAGE) if more else None,
    )
    return Result(GuideResponse(rules=items), coverage=coverage)


def guidance_checks(ctx: Context) -> list[CheckResult]:
    """Sizes, content, triggers and stale overrides (A-12, A-13, A-18)."""
    shared = load_rules()
    problems = rule_problems(shared)
    total = sum(len(r.text) for r in shared)
    applied = apply_overrides(shared, ctx.data_root)
    flagged = bool(applied.stale or applied.problems)
    summary = problems[0] if problems else f"{len(shared)} rules, {total} characters."
    return [
        CheckResult(
            id="guidance.rules",
            status="fail" if problems else "ok",
            summary=summary[:160],
            fix="Report this: the shared guidance is invalid." if problems else None,
        ),
        CheckResult(
            id="guidance.overrides",
            status="warn" if flagged else "ok",
            summary=(
                f"{len(applied.stale)} overrides need re-checking, "
                f"{len(applied.problems)} were ignored."
            ),
            fix="Review the private guidance patches against the current rules."
            if flagged
            else None,
        ),
    ]


def source_checks(ctx: Context) -> list[CheckResult]:
    """The sources' stored health, then one check per source that needs sign-in, carrying the
    exact fix to give the owner, then older mail and folder sync."""
    health = repo.health_rows(ctx.db)
    bad = sorted(s for s, row in health.items() if row.state is not HealthState.OK)
    summary = f"{len(bad)} of {len(health)} sources need attention."
    held = repo.mail_held(ctx.db)
    unsynced = repo.sync_failures(ctx.db)
    sign_in = [
        CheckResult(
            id="sources.sign_in",
            status="warn",
            summary=f"{source} needs the owner to sign in again."[:SUMMARY_MAX],
            fix=(health[source].fix or "Ask the owner to sign in to this source again.")[:FIX_MAX],
        )
        for source in bad
        if health[source].state is HealthState.SIGN_IN_NEEDED
    ]
    return [
        CheckResult(
            id="sources.health",
            status="warn" if bad else "ok",
            summary=(summary + (" " + ", ".join(bad) if bad else ""))[:160],
            fix="Ask the user to check the listed sources." if bad else None,
        ),
        *sign_in,
        CheckResult(
            id="sources.older_mail",
            status="warn" if held else "ok",
            summary=(
                "; ".join(f"{s}: {h.start} to {h.end} UTC, {h.state}" for s, h in held)
                if held
                else "No mail is held back as too old."
            )[:160],
            fix="Ask the owner whether to read it, then answer through next." if held else None,
        ),
        CheckResult(
            id="sources.sync",
            status="warn" if unsynced or ctx.rehearsal else "ok",
            summary=_sync_summary(ctx, unsynced),
            fix="Say the report is partly verified; the folders are tried again every tick."
            if unsynced and not ctx.rehearsal
            else None,
        ),
    ]


def _sync_summary(ctx: Context, unsynced: list[tuple[str, repo.SyncFolder]]) -> str:
    if ctx.rehearsal:
        return "Rehearsal reads the Thunderbird cache without refreshing folders."
    if unsynced:
        counts = Counter(source for source, _ in unsynced)
        return "; ".join(f"{s}: {n} folder(s) not synced" for s, n in counts.items())[:160]
    done = [(s, repo.sync_state(ctx.db, s)) for s in ctx.sources.daily_mail()]
    last = [f"{s}: {st[0]}" for s, st in done if st is not None and st[0] is not None]
    if not last:
        return "No folder sync has been recorded."
    return ("Every folder was synced. Last complete: " + ", ".join(last))[:160]


HANDLERS: dict[ToolName, Handler] = {
    ToolName.START: start,
    ToolName.NEXT: next_work,
    ToolName.GUIDE: guide,
}
"""Tool name to handler, for the tools this track owns (schema/registry.py)."""

DOCTOR_CHECKS: list[tuple[DoctorCheck, DoctorCheckFn]] = [
    (DoctorCheck.GUIDANCE, guidance_checks),
    (DoctorCheck.SOURCES, source_checks),
    (DoctorCheck.SOURCES, sent_copy_checks),
]
"""Checks this track contributes to `doctor`."""

HOOKS: Hooks | None = _HOOKS
"""The tick and reply decorator (A-6, A-19)."""
