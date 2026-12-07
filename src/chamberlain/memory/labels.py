"""A category for a calendar event, given by the agent with `keep` (kind `label`).

Contract: docs/contracts/02-tools.md (T-10) and 06-memory.md (event labels). The agent names a
calendar event handle and writes `category` or `category | short title`. The category is one of
seven fixed words; the short title stands in for a vague invite title in the viewer only (the
calendar itself is never changed). A label belongs to the event as a person sees it (title,
start, end, all day), so the same event on two calendars shares it.
"""

import logging
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from chamberlain.app.context import Context, Result
from chamberlain.attention import repo as attention_repo
from chamberlain.attention.models import LabelNeed
from chamberlain.attention.tuning import (
    LABEL_MAX,
    LABEL_PAGE_LIMIT,
    LABEL_PAGES,
    LABEL_WINDOW_DAYS,
)
from chamberlain.domain.calendar import CalendarQuery, EventFields, Response
from chamberlain.domain.canonical import sha256_text
from chamberlain.domain.handles import HandleKind, handle_kind
from chamberlain.domain.timefmt import ts
from chamberlain.memory import refs, repo
from chamberlain.ports.page import pages
from chamberlain.schema.errors import ChamberlainError, ErrorCode
from chamberlain.schema.safelog import log_failure
from chamberlain.schema.tools import ForgetResponse, KeepKind, KeepRequest, KeepResponse
from chamberlain.store.db import transaction

log = logging.getLogger("chamberlain.memory")

CATEGORIES: tuple[str, ...] = (
    "work",
    "personal",
    "social",
    "travel",
    "health",
    "occasion",
    "home",
)
"""What each word means is in guidance (`calendar.label`); the viewer gives each a colour."""
TITLE_MAX = 120
RETENTION_DAYS = 365


def event_identity(fields: EventFields) -> str:
    """The same event on two calendars gives the same identity."""
    title = " ".join(fields.title.split()).casefold()
    start = fields.start.astimezone(UTC).isoformat()
    end = fields.end.astimezone(UTC).isoformat()
    return sha256_text("|".join([title, start, end, str(fields.all_day)]))


def last_day(fields: EventFields) -> str:
    """The UTC date the event ends on (an end exactly at midnight belongs to the day before)."""
    end = max(fields.start, fields.end - timedelta(seconds=1))
    return end.astimezone(UTC).date().isoformat()


def parse_label(text: str) -> tuple[str, str]:
    """`(category, title)` from the agent's text, or `request.invalid` saying what is allowed."""
    category, _, title = text.partition("|")
    word = category.strip().lower()
    short = " ".join(title.split())
    if word not in CATEGORIES or len(short) > TITLE_MAX:
        raise ChamberlainError(
            ErrorCode.REQUEST_INVALID,
            f"A label is one of {', '.join(CATEGORIES)}, then optionally a bar and a short "
            f"title of at most {TITLE_MAX} characters.",
            field="text",
        )
    return word, short


def keep_label(ctx: Context, request: KeepRequest) -> Result:
    """Give one calendar event a category. A repeat replaces the earlier label."""
    assert request.text is not None
    assert request.owner is not None
    owner = request.owner
    if handle_kind(owner) is not HandleKind.CALENDAR_EVENT:
        raise ChamberlainError(
            ErrorCode.REQUEST_WRONG_KIND,
            "A label goes on a calendar event. Find the event, then name its handle.",
            field="owner",
        )
    category, title = parse_label(request.text)
    source, locator = refs.locate(ctx.db, owner)
    event = ctx.sources.calendar_port(source).read(source, locator)
    with transaction(ctx.db):
        repo.upsert_event_label(
            ctx.db,
            identity=event_identity(event.fields),
            category=category,
            title=title,
            last_day=last_day(event.fields),
            now=ts(ctx.clock.now()),
        )
        attention_repo.expire_label_events(
            ctx.db, event_identity(event.fields), ts(ctx.clock.now())
        )
    stored = f"{category}|{title}"
    return Result(
        KeepResponse(
            handle=owner,
            kind=KeepKind.LABEL,
            size=len(stored.encode()),
            sha256=sha256_text(stored),
        )
    )


def trim(ctx: Context) -> int:
    """Delete labels of events that ended more than a year ago."""
    edge = (ctx.clock.now() - timedelta(days=RETENTION_DAYS)).date().isoformat()
    with transaction(ctx.db):
        return repo.delete_event_labels_before(ctx.db, edge)


@dataclass(frozen=True)
class UnlabelledRead:
    events: tuple[LabelNeed, ...]
    """The earliest `LABEL_MAX` of them."""
    total: int
    """How many there are in all, counted once each however many calendars hold them."""
    complete: bool
    """False when a calendar could not be read in full, so there may be more."""


def _read_window(ctx: Context, source: str, now: datetime) -> list[tuple[str, EventFields]] | None:
    """`(locator, fields)` of the source's live events in the window, or None if not fully read."""
    port = ctx.sources.calendar_port(source)
    query = CalendarQuery(
        start=now,
        end=now + timedelta(days=LABEL_WINDOW_DAYS),
        limit=LABEL_PAGE_LIMIT,
        include_cancelled=False,
    )
    found: list[tuple[str, EventFields]] = []
    for page in pages(lambda cursor: port.events(source, query, cursor), limit=LABEL_PAGES):
        for event in page.items:
            if event.my_response is Response.DECLINED or ctx.sources.is_hidden_event_title(
                event.fields.title
            ):
                continue
            found.append((event.locator, event.fields))
        if page.gaps:
            return None
        if page.cursor is None:
            return found if page.complete else None
    return None


def unlabelled_events(ctx: Context) -> UnlabelledRead:
    """Events starting within `LABEL_WINDOW_DAYS` that carry no category, one per real event.

    Reads each calendar the owner commits to (not those kept for information), a bounded number
    of pages. The same event on two calendars has one identity and counts once. Nothing is
    written to a provider; only the event's handle is recorded so the agent can name it."""
    now = ctx.clock.now()
    labelled = {str(r["identity"]) for r in repo.event_labels_since(ctx.db, now.date().isoformat())}
    wanted: dict[str, tuple[str, str, EventFields]] = {}
    complete = True
    for source in ctx.sources.daily_calendars():
        if source in ctx.sources.information_only:
            continue
        try:
            read = _read_window(ctx, source, now)
        except Exception:
            log_failure(log, "calendar read for labels failed for %s", source)
            read = None
        if read is None:
            complete = False
            continue
        for locator, fields in read:
            identity = event_identity(fields)
            if identity not in labelled and identity not in wanted:
                wanted[identity] = (source, locator, fields)
    ordered = sorted(wanted.items(), key=lambda item: (item[1][2].start, item[0]))
    events = tuple(
        LabelNeed(
            refs.remember(ctx.db, ctx.clock, HandleKind.CALENDAR_EVENT, source, locator),
            identity,
            fields.start,
        )
        for identity, (source, locator, fields) in ordered[:LABEL_MAX]
    )
    return UnlabelledRead(events, len(ordered), complete)


def _pair(ctx: Context, one: str, other: str) -> tuple[str, str, str]:
    """The two events' identities in order, and the later of their last days."""
    found: list[tuple[str, str]] = []
    for handle in (one, other):
        if handle_kind(handle) is not HandleKind.CALENDAR_EVENT:
            raise ChamberlainError(
                ErrorCode.REQUEST_WRONG_KIND, "A pair is two calendar events.", field="owner"
            )
        source, locator = refs.locate(ctx.db, handle)
        fields = ctx.sources.calendar_port(source).read(source, locator).fields
        found.append((event_identity(fields), last_day(fields)))
    first, second = sorted(found)
    return first[0], second[0], max(first[1], second[1])


def keep_pair(ctx: Context, request: KeepRequest) -> Result:
    """Record that two calendar events are `same` or were checked and have `no_clash` (T-10e)."""
    owner, other, text, reason = request.owner, request.from_handle, request.text, request.reason
    assert owner is not None
    assert other is not None
    assert text is not None
    assert reason is not None
    first, second, day = _pair(ctx, owner, other)
    row = {"a": first, "b": second, "kind": text, "reason": reason}
    with transaction(ctx.db):
        repo.upsert_event_pair(ctx.db, {**row, "last_day": day, "decided_at": ts(ctx.clock.now())})
    return Result(KeepResponse(handle=owner, kind=KeepKind.PAIR))


def forget_pair(ctx: Context, one: str, other: str) -> Result:
    first, second, _ = _pair(ctx, one, other)
    with transaction(ctx.db):
        gone = repo.delete_event_pair(ctx.db, first, second)
    if not gone:
        raise ChamberlainError(ErrorCode.REQUEST_UNKNOWN_HANDLE, "No decision on that pair.")
    return Result(ForgetResponse(handle=one, released=True, deleted=True))
