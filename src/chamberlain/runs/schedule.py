"""The schedule record: which passes are due, when, in which zone.

Contract: docs/contracts/07-attention.md (`schedule.pass_due`) and docs/contracts/09-storage.md.
The operating system scheduler only wakes `chamberlain tick`; what is due is decided here,
so a missed wake-up shows as a missed run rather than silently disappearing.
"""

import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from chamberlain.app.context import Context
from chamberlain.runs import repo
from chamberlain.runs.models import PassKind, ScheduleRow
from chamberlain.runs.tuning import PRESYNC_MAX_MINUTES, SYNC_PRESYNC_MINUTES, WEEKDAYS_ALL
from chamberlain.schema.errors import ChamberlainError, ErrorCode
from chamberlain.store.db import transaction
from chamberlain.store.migrate import stamp

REHEARSAL_SCHEDULE = "rehearsal"
REHEARSAL_AGENT = "rehearsal"

_NAME = re.compile(r"^[a-z0-9_.-]{1,40}$")
_TIME = re.compile(r"^([01][0-9]|2[0-3]):[0-5][0-9]$")


@dataclass(frozen=True)
class ScheduleSpec:
    """One pass the person wants: `kind` at `at_local` on `weekdays` (ISO, Monday is 1)."""

    name: str
    kind: PassKind
    at_local: str
    zone: str
    weekdays: frozenset[int] = frozenset(range(1, 8))
    enabled: bool = True
    presync_minutes: int = SYNC_PRESYNC_MINUTES
    """Minutes before `at_local` that the tick syncs mail folders for this pass (0: not at all)."""


def _invalid(message: str, field: str) -> ChamberlainError:
    return ChamberlainError(ErrorCode.CONFIG_INVALID, message, field=field)


def validate(spec: ScheduleSpec) -> ScheduleSpec:
    """The spec, or `config.invalid` naming the field that is wrong."""
    if not _NAME.match(spec.name):
        raise _invalid("A schedule name is 1 to 40 of a-z, 0-9, dot, dash, underscore.", "name")
    if not _TIME.match(spec.at_local):
        raise _invalid("A schedule time is HH:MM on a 24-hour clock.", "at_local")
    if not spec.weekdays or not spec.weekdays <= frozenset(range(1, 8)):
        raise _invalid("Weekdays are numbers 1 (Monday) to 7 (Sunday).", "weekdays")
    if not 0 <= spec.presync_minutes <= PRESYNC_MAX_MINUTES:
        raise _invalid(
            f"The sync before a pass is 0 to {PRESYNC_MAX_MINUTES} minutes (0 turns it off).",
            "presync_minutes",
        )
    try:
        ZoneInfo(spec.zone)
    except (ZoneInfoNotFoundError, ValueError, OSError):
        raise _invalid("That time zone is not known.", "zone") from None
    return spec


def due_instant(at_local: str, day: str, zone: ZoneInfo) -> datetime:
    """The UTC instant a pass at `at_local` on local `day` (YYYY-MM-DD) comes due."""
    return datetime.fromisoformat(f"{day}T{at_local}").replace(tzinfo=zone).astimezone(UTC)


def _weekdays_text(days: Iterable[int]) -> str:
    return ",".join(str(day) for day in sorted(set(days))) or WEEKDAYS_ALL


def set_schedule(ctx: Context, spec: ScheduleSpec) -> ScheduleRow:
    """Add or replace one schedule."""
    valid = validate(spec)
    with transaction(ctx.db):
        repo.upsert_schedule(
            ctx.db,
            name=valid.name,
            kind=valid.kind.value,
            at_local=valid.at_local,
            weekdays=_weekdays_text(valid.weekdays),
            zone=valid.zone,
            enabled=valid.enabled,
            presync_minutes=valid.presync_minutes,
            now=stamp(ctx.clock),
        )
    return next(row for row in repo.schedules(ctx.db) if row.name == valid.name)


def apply_schedules(ctx: Context, specs: Sequence[ScheduleSpec]) -> list[ScheduleRow]:
    """Make the record equal to `specs`: the configuration's schedule is the only source.

    Validation happens first, so a bad entry changes nothing. A schedule that is no longer
    named is removed together with its runs (the foreign key cascades).
    """
    valid = [validate(spec) for spec in specs]
    names = {spec.name for spec in valid}
    if len(names) != len(valid):
        raise _invalid("Two schedules have the same name.", "name")
    with transaction(ctx.db):
        for spec in valid:
            set_schedule(ctx, spec)
        for row in repo.schedules(ctx.db):
            if ctx.rehearsal and row.name == REHEARSAL_SCHEDULE:
                continue
            if row.name not in names:
                repo.delete_schedule(ctx.db, row.name)
    return repo.schedules(ctx.db)


def chat_title(day: str) -> str:
    """The day chat's title for a local day (YYYY-MM-DD): one format for the prompt that asks
    Codex to set it and for the name the harness gives a Claude session."""
    year, month, date = day.split("-")
    return f"Mail check {date}/{month}/{year}"


def pass_opening(
    name: str,
    kind: str,
    zone: str,
    *,
    day: str | None = None,
    dispatch_token: str | None = None,
    agent: str = "codex",
) -> str:
    """The chat-title sentence, the name of the pass and the `start` instruction: the head of the
    first prompt of every pass, staged or not. Only Codex is asked to title its chat (it has a
    tool for it); the harness names a Claude session itself."""
    local_day = f"today's date in {zone} (YYYY-MM-DD)" if day is None else f"{day} ({zone})"
    start = f'Call `start` with purpose "scheduled" and scheduled_day set to {local_day}. '
    if dispatch_token is not None:
        start = (
            f'Call `start` with purpose "scheduled", scheduled_day "{day}" and '
            f'scheduled_dispatch "{dispatch_token}". If start fails, stop this pass. '
        )
    if day is None:
        title = f'"Mail check DD/MM/YYYY" using today\'s date in {zone}'
    else:
        title = f'"{chat_title(day)}"'
    first = (
        ""
        if agent == "claude"
        else f"First, use `set_thread_title` to title this chat {title}, unless it already has "
        "that title. "
    )
    return f"{first}Do the scheduled {name} pass ({kind}) with the chamberlain tools. " + start


def pass_prompt(
    name: str,
    kind: str,
    zone: str,
    *,
    day: str | None = None,
    dispatch_token: str | None = None,
) -> str:
    """The one prompt of a pass that is not staged (an agent-app automation, `schedule prompts`)."""
    return (
        pass_opening(name, kind, zone, day=day, dispatch_token=dispatch_token)
        + "Then follow `next` until the pass is done, and keep the report under the run "
        "when `report.due` arrives. Use Google Chrome for any browsing. Stop when done."
    )


def list_schedules(ctx: Context) -> list[ScheduleRow]:
    return repo.schedules(ctx.db)
