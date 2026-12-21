"""The tick and the reply decorator.

`decorate` sets only
`next` (when empty), `guidance` and `notices`, never fails, and keeps the reply
within `MAX_REPLY_CHARS` by dropping guidance to pointers before anything else.
"""

import logging
from dataclasses import dataclass
from typing import cast

from chamberlain.app.context import Context
from chamberlain.attention import inbox, repo, sessions, tick
from chamberlain.attention.models import EventRow
from chamberlain.attention.overrides import effective_rules
from chamberlain.attention.owner_rules import INLINE_MAX
from chamberlain.attention.rules import Rule
from chamberlain.attention.selection import Chosen, Selected, Situation, select
from chamberlain.attention.triage import TRIAGE_RULE_IDS, parts_of
from chamberlain.attention.work import next_step, notice
from chamberlain.limits import (
    MAX_REPLY_CHARS,
    NEXT_STEPS_MAX,
    NOTICE_PRIORITY,
    NOTICES_MAX,
    RULE_MAX_CHARS,
)
from chamberlain.memory import quarantine_notice
from chamberlain.runs import dispatch_repo
from chamberlain.runs.dispatch import guard_start, session_zone
from chamberlain.runs.stages import OWNER_GROUP
from chamberlain.schema.base import Model, ToolName
from chamberlain.schema.envelope import GuidanceItem, NextStep, Notice, Reply
from chamberlain.schema.registry import ToolSpec
from chamberlain.schema.safelog import log_failure
from chamberlain.schema.tools import NextRequest, StartRequest, ToolRequest
from chamberlain.store.db import transaction
from chamberlain.store.migrate import stamp

log = logging.getLogger("chamberlain.attention")

PULL_TOOLS = frozenset({ToolName.START, ToolName.NEXT})
"""Replies that already carry work items never piggyback notices (the pull route)."""

_HANDLE_PREFIXES = ("card_", "act_", "op_", "grant_", "msg_", "cev_", "con_", "art_", "evt_")


@dataclass
class _Draft:
    full: list[Chosen]
    pointers: list[Chosen]
    notices: list[tuple[EventRow, Notice]]
    next: tuple[NextStep, ...]
    moved: quarantine_notice.Untold | None = None
    """What the sweeper moved to quarantine and the agent has not been told (M-26)."""


def _named_subjects(request: dict[str, object]) -> list[str]:
    found = [v for v in request.values() if isinstance(v, str) and v.startswith(_HANDLE_PREFIXES)]
    return sorted(set(found))


def _items(chosen: Chosen) -> list[GuidanceItem]:
    """One item per rule; the owner's long groups go in numbered parts, wording unchanged."""
    rule = chosen.rule
    if len(rule.text) <= RULE_MAX_CHARS:
        return [GuidanceItem(id=rule.id, version=rule.version, text=rule.text)]
    parts = parts_of(rule.text, RULE_MAX_CHARS - 12)
    return [
        GuidanceItem(id=rule.id, version=rule.version, text=f"({i}/{len(parts)}) {part}")
        for i, part in enumerate(parts, 1)
    ]


class AttentionHooks:
    """Implements `app.context.Hooks`."""

    def guard(self, ctx: Context, spec: ToolSpec, request: ToolRequest) -> None:
        """Stop any tool for a stale scheduled run (R10, the old wrong-day guard).

        A scheduled start counts only when the wake adapter says which day it was
        meant for; without that it is treated as a live chat.
        """
        if isinstance(request, StartRequest):
            day = request.scheduled_day
            if (
                request.purpose == "scheduled"
                and request.scheduled_dispatch is None
                and day
                and sessions.is_stale_day(day, ctx.clock, session_zone(ctx, request.resume))
            ):
                raise sessions.stop_error()
            guard_start(ctx, request)
            return
        if request.session is None:
            return
        row = repo.get_session(ctx.db, request.session)
        if (
            row is not None
            and row.purpose == "scheduled"
            and sessions.is_stale_scheduled(row, ctx.clock, session_zone(ctx, row.handle))
        ):
            raise sessions.stop_error()
        if ctx.dispatch_passes and row is not None and row.purpose == "scheduled" and row.ended_at:
            raise sessions.pass_stop("This scheduled session ended. Stop this pass.")

    def resolve_session(self, ctx: Context, request: ToolRequest) -> str | None:
        """A later stage of a scheduled pass may name the pass's dispatch code instead of the
        session; the session that code started is found here, before any other check. A code whose
        `start` was refused still gets its queued later stages, which must stop."""
        if isinstance(request, NextRequest) and request.scheduled_dispatch is not None:
            attempt = dispatch_repo.find(ctx.db, request.scheduled_dispatch)
            if attempt is not None and attempt.state != "started":
                raise sessions.pass_stop("No pass was started with this scheduled_dispatch.")
            return None if attempt is None else attempt.session
        return None

    def tick(self, ctx: Context) -> None:
        tick.tick(ctx)

    def decorate(
        self, ctx: Context, spec: ToolSpec, request: ToolRequest, reply: Reply[Model]
    ) -> Reply[Model]:
        try:
            return self._decorate(ctx, spec, request, reply)
        except Exception:
            log_failure(log, "decorating the reply failed")
            return reply

    def _decorate(
        self, ctx: Context, spec: ToolSpec, request: ToolRequest, reply: Reply[Model]
    ) -> Reply[Model]:
        db = ctx.db
        session = ctx.session
        if session is None and reply.data is not None:
            named = getattr(reply.data, "session", None)
            session = named if isinstance(named, str) else None
        row = None if session is None else repo.get_session(db, session)
        active = row is not None and row.ended_at is None
        work_events = self._work_events(ctx, reply)
        request_dict = request.model_dump(mode="json", exclude_none=True)
        concerned = repo.events_by_subject(db, _named_subjects(request_dict))
        notice_events: list[EventRow] = []
        # Inside a staged pass the pull already covers everything, in its own stage. A notice
        # would show an item out of turn and count it as delivered, so its stage never offered it.
        staged = (
            active
            and session is not None
            and bool(repo.stage_scopes(db, session, repo.STAGE_BEGUN))
        )
        if active and session is not None and not staged and spec.name not in PULL_TOOLS:
            shown = {e.handle for e in work_events}
            notice_events = [
                e
                for e in repo.candidates(
                    db, session, NOTICES_MAX + len(shown), min_priority=NOTICE_PRIORITY
                )
                if e.handle not in shown
            ][:NOTICES_MAX]
        events = {e.handle: e for e in [*work_events, *notice_events, *concerned]}
        situation = Situation(
            tool=spec.name.value,
            request=request_dict,
            reply=reply.model_dump(mode="json", exclude_none=True),
            error_code=None if reply.error is None else reply.error.code.value,
            error_category=None if reply.error is None else reply.error.category.value,
            events=tuple(events.values()),
        )
        rules = tuple(rule for rule in effective_rules(ctx) if rule.id not in TRIAGE_RULE_IDS)
        ledger = repo.delivered_versions(db, session) if active and session is not None else {}
        picked = select(rules, situation, ledger)
        beginning = self._stage_group(request, rules, ledger, picked)
        # Not an inbox item, so neither the pull route nor a staged pass holds it back.
        moved = quarantine_notice.untold(db, ctx.data_root) if active else None
        if moved is not None:
            notice_events = notice_events[: NOTICES_MAX - 1]
        draft = _Draft(
            full=[*picked.full, *beginning.full],
            pointers=[*picked.pointers, *beginning.pointers],
            notices=[(e, notice(e)) for e in notice_events],
            next=reply.next,
            moved=moved,
        )
        if not reply.next and draft.notices:
            draft.next = tuple(next_step(e) for e, _ in draft.notices)[:NEXT_STEPS_MAX]
        result = self._fit(reply, draft)
        if active and session is not None:
            self._record(ctx, session, result, draft)
        return result

    @staticmethod
    def _stage_group(
        request: ToolRequest,
        rules: tuple[Rule, ...],
        ledger: dict[tuple[str, str], int],
        picked: Selected,
    ) -> Selected:
        """The owner's own group for a stage arrives when the stage first asks for work, even when
        no event or search of the usual kind has brought it yet. Nothing is copied: it is the same
        rule, recorded in the same ledger, so it comes once per session."""
        stage = request.stage if isinstance(request, NextRequest) else None
        group = OWNER_GROUP.get(stage) if stage is not None else None
        rule = next((r for r in rules if group and r.id == f"owner.{group}"), None)
        if (
            rule is None
            or ledger.get((rule.id, "session")) == rule.version
            or any(c.rule.id == rule.id for c in (*picked.full, *picked.pointers))
        ):
            return Selected((), ())
        chosen = Chosen(rule, ("session",))
        if len(rule.text) <= INLINE_MAX:
            return Selected((chosen,), ())
        return Selected((), (chosen,))

    @staticmethod
    def _work_events(ctx: Context, reply: Reply[Model]) -> list[EventRow]:
        work: object = getattr(reply.data, "work", None)
        if not isinstance(work, tuple):
            return []
        items = cast(tuple[object, ...], work)
        handles = [h for h in (getattr(w, "event", None) for w in items) if isinstance(h, str)]
        return repo.events_by_handles(ctx.db, handles)

    @staticmethod
    def _build(reply: Reply[Model], draft: _Draft, *, notices: bool) -> Reply[Model]:
        items = [item for c in draft.full for item in _items(c)] + [
            GuidanceItem(id=c.rule.id, version=c.rule.version, more=f"guide {c.rule.id}")
            for c in draft.pointers
        ]
        moved = () if draft.moved is None else (draft.moved.notice,)
        shown = (*moved, *(n for _, n in draft.notices)) if notices else ()
        steps = draft.next if (notices or reply.next) else ()
        return reply.model_copy(update={"guidance": tuple(items), "notices": shown, "next": steps})

    def _fit(self, reply: Reply[Model], draft: _Draft) -> Reply[Model]:
        """Degrade guidance to pointers, then drop pointers, then notices (A-19)."""
        result = self._build(reply, draft, notices=True)
        while result.size() > MAX_REPLY_CHARS and draft.full:
            lowest = min(draft.full, key=lambda c: (c.rule.priority, c.rule.id))
            draft.full.remove(lowest)
            if len(draft.pointers) < 3:
                draft.pointers.append(lowest)
            result = self._build(reply, draft, notices=True)
        if result.size() > MAX_REPLY_CHARS:
            draft.pointers.clear()
            result = self._build(reply, draft, notices=True)
        if result.size() > MAX_REPLY_CHARS:
            draft.notices.clear()
            draft.moved = None
            draft.next = reply.next
            result = self._build(reply, draft, notices=False)
        return result

    @staticmethod
    def _record(ctx: Context, session: str, result: Reply[Model], draft: _Draft) -> None:
        """Step 6: record the guidance and notices that the final reply actually carried."""
        shown_rules = {g.id for g in result.guidance}
        try:
            with transaction(ctx.db):
                for chosen in (*draft.full, *draft.pointers):
                    if chosen.rule.id in shown_rules and chosen.rule.once_per != "always":
                        for scope in chosen.scopes:
                            repo.record_delivery(
                                ctx.db,
                                session,
                                chosen.rule.id,
                                chosen.rule.version,
                                scope,
                                stamp(ctx.clock),
                            )
                shown = {n.event for n in result.notices}
                events = [e for e, _ in draft.notices if e.handle in shown]
                inbox.deliver(ctx.db, ctx.clock, session, events)
                if draft.moved is not None and draft.moved.notice in result.notices:
                    quarantine_notice.mark_told(ctx.db, ctx.clock, draft.moved)
        except Exception:
            log_failure(log, "recording deliveries failed")


HOOKS = AttentionHooks()
