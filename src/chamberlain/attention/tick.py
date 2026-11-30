"""The tick: collect, detect, reconcile, then the other tracks' steps.

Contract: docs/contracts/07-attention.md (A-6, A-7). A tick never raises.
"""

import logging
from collections.abc import Iterable

from chamberlain import codeprint
from chamberlain.app.context import Context, TickStep
from chamberlain.attention import grant_tidy, inbox, repo, sessions, sync, vanished
from chamberlain.attention.collect import collect, due_actions, waiting_data
from chamberlain.attention.detectors import DETECTORS
from chamberlain.attention.models import DetectorInput, EventDraft
from chamberlain.attention.tuning import PASS_NEEDS_TICK, PASS_ONLY, RERAISE_AT_PASS
from chamberlain.domain.events import EventKind
from chamberlain.domain.timefmt import parse, ts
from chamberlain.limits import TICK_MIN_INTERVAL_SECONDS
from chamberlain.memory import labels, rotation
from chamberlain.runs import repo as runs_repo
from chamberlain.schema.safelog import log_failure
from chamberlain.store.db import transaction
from chamberlain.store.migrate import stamp
from chamberlain.store.schema import get_state, set_state

log = logging.getLogger("chamberlain.attention")

WAKE_EXIT_STATUS = 10


def _run_steps(ctx: Context, steps: Iterable[TickStep]) -> None:
    for step in steps:
        try:
            step(ctx)
        except Exception:
            log_failure(log, "tick step %s failed", getattr(step, "__name__", "step"))


def _tick_key(ctx: Context) -> str:
    return "attention.rehearsal_last_tick_at" if ctx.rehearsal else "attention.last_tick_at"


def _due(ctx: Context) -> bool:
    last = get_state(ctx.db, _tick_key(ctx))
    if last is None:
        return True
    elapsed = ctx.clock.now() - parse(last)
    return elapsed.total_seconds() >= TICK_MIN_INTERVAL_SECONDS


def _claim(ctx: Context) -> bool:
    """Take the next tick at its start, atomically. Another caller (the agent, the viewer, a
    scheduled pass, live-test workers) that finds it taken skips instead of running the same
    collection at the same time (found live, 2026-11-25: eight callers all collected at once).
    """
    with transaction(ctx.db):
        if not _due(ctx):
            return False
        set_state(ctx.db, ctx.clock, _tick_key(ctx), stamp(ctx.clock))
    return True


def _refresh_report(ctx: Context) -> None:
    """Deliver a newly attached pass's report outline without polling its providers again."""
    kind = EventKind.REPORT_DUE
    data = DetectorInput(now=ctx.clock.now(), runs_due=tuple(runs_repo.due_runs(ctx.db)))
    inbox.reconcile(ctx.db, ctx.clock, DETECTORS[kind](data), evaluated=frozenset({kind}))


def refresh_mail_work(ctx: Context) -> None:
    kind = EventKind.MAIL_NEW_UNMATCHED
    data = DetectorInput(now=ctx.clock.now(), mail=tuple(repo.mail_batches(ctx.db)))
    inbox.reconcile(ctx.db, ctx.clock, DETECTORS[kind](data), evaluated=frozenset({kind}))


def refresh_pass_work(ctx: Context) -> None:
    """A new scheduled pass sees deferred mail and still-due actions even between ticks."""
    repo.release_deferred_mail(ctx.db)
    refresh_mail_work(ctx)
    refresh_action_work(ctx, new_pass=True)
    refresh_waiting_work(ctx)


def refresh_upkeep_work(ctx: Context, *, resumed: bool = False) -> None:
    """At the start of a scheduled pass, offer it the cards to check and the events to label.

    The cards are the open ones checked longest ago (store only). The events are the unlabelled
    ones in the next week, read from the calendars (bounded, never written). A calendar that
    could not be read in full leaves the label events as they are. A resumed pass is offered
    again the cards it was given and has not decided, not a further set. A failure here never
    fails the start."""
    now = ctx.clock.now()
    try:
        cards = tuple(
            rotation.cards_of(ctx.db, now, repo.rotation_offered(ctx.db))
            if resumed
            else rotation.rotation_cards(ctx.db, now)
        )
        kind = EventKind.CARD_ROTATION_DUE
        inbox.reconcile(
            ctx.db,
            ctx.clock,
            DETECTORS[kind](DetectorInput(now=now, rotation=cards)),
            evaluated=frozenset({kind}),
            new_pass=True,
        )
    except Exception:
        log_failure(log, "offering the upkeep rotation failed")
    try:
        found = labels.unlabelled_events(ctx)
        kind = EventKind.CALENDAR_LABEL_NEEDED
        inbox.reconcile(
            ctx.db,
            ctx.clock,
            DETECTORS[kind](DetectorInput(now=now, unlabelled=found.events)),
            evaluated=frozenset({kind}),
            hold=frozenset() if found.complete else frozenset({kind}),
            new_pass=True,
        )
    except Exception:
        log_failure(log, "offering events to label failed")


def refresh_waiting_work(ctx: Context) -> None:
    """At a new scheduled pass, offer again what still waits on the owner (A-3).

    Kinds the store can judge are reconciled now. Kinds that need provider data are forgotten
    as handled, so the next tick raises them again if they are still true."""
    stored = (
        RERAISE_AT_PASS
        - PASS_NEEDS_TICK
        - PASS_ONLY
        - {EventKind.ACTION_DUE, EventKind.REMINDER_DUE}
    )
    with transaction(ctx.db):
        for event in repo.handled_by_key(ctx.db).values():
            if event.kind in PASS_NEEDS_TICK:
                repo.delete_event(ctx.db, event.handle)
        data = waiting_data(ctx)
        inbox.reconcile(
            ctx.db,
            ctx.clock,
            (draft for kind in stored for draft in DETECTORS[kind](data)),
            evaluated=frozenset(stored),
            new_pass=True,
        )


def refresh_action_work(ctx: Context, *, new_pass: bool = False) -> None:
    """Recheck stored actions before offering them, even between provider ticks."""
    kinds = (EventKind.ACTION_DUE, EventKind.REMINDER_DUE)
    with transaction(ctx.db):
        now = ctx.clock.now()
        data = DetectorInput(now=now, actions=tuple(due_actions(ctx.db, ts(now))))
        inbox.reconcile(
            ctx.db,
            ctx.clock,
            (draft for kind in kinds for draft in DETECTORS[kind](data)),
            evaluated=frozenset(kinds),
            new_pass=new_pass,
        )


def tick(ctx: Context, *, force: bool = False) -> bool:
    """Run one tick. Returns True when detectors ran, False when it was skipped."""
    _run_steps(ctx, ctx.tick_steps.always)
    try:
        if ctx.session is not None:
            sessions.touch(ctx.db, ctx.clock, ctx.session)
        sessions.end_idle(ctx.db, ctx.clock)
    except Exception:
        log_failure(log, "session upkeep failed")
    try:
        if not force and not _claim(ctx):
            _refresh_report(ctx)
            return False
        try:
            sync.presync(ctx)
        except Exception:
            log_failure(log, "the sync before a scheduled pass failed")
        collected = collect(ctx)
        drafts: list[EventDraft] = []
        evaluated: set[EventKind] = set()
        for kind, detector in DETECTORS.items():
            if kind in PASS_ONLY:
                continue  # raised on their own cadence, never expired by a tick's silence
            try:
                found = list(detector(collected.data))
            except Exception:
                log_failure(log, "detector %s failed", kind.value)
                continue
            drafts.extend(found)
            evaluated.add(kind)
        inbox.reconcile(
            ctx.db,
            ctx.clock,
            drafts,
            evaluated=frozenset(evaluated),
            unreadable_sources=collected.unreadable,
            hold=frozenset({EventKind.CALENDAR_CONFLICT})
            if collected.unreadable_calendars
            else frozenset(),
        )
        with transaction(ctx.db):
            set_state(ctx.db, ctx.clock, _tick_key(ctx), stamp(ctx.clock))
        if not codeprint.out_of_date():  # old code must not run maintenance by new rules (A-40)
            _run_steps(ctx, ctx.tick_steps.extra)
        _run_steps(ctx, (vanished.clear_gone, refresh_mail_work, grant_tidy.raise_when_due))
        return True
    except Exception:
        log_failure(log, "tick failed")
        return False


def wake_status(ctx: Context) -> int:
    """10 when events wait and no scheduled pass is in progress, else 0 (A-6, Delivery 3).

    A chat with the agent never holds the signal back: only another scheduled pass at work does.
    """
    waiting = repo.count_undelivered(ctx.db) > 0
    return WAKE_EXIT_STATUS if waiting and not repo.scheduled_pass_in_progress(ctx.db) else 0
