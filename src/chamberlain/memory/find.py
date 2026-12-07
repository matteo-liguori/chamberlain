"""The `find` tool: handles and one-line hits, never a body.

Remote text appears only inside `content` (E-7). Reads go through the source
router and never change read state (P-3).
"""

from collections.abc import Callable, Iterable
from datetime import timedelta
from typing import cast

from pydantic import BaseModel

from chamberlain.app.context import Context, Result
from chamberlain.attention.repo import pending_mail_keys
from chamberlain.domain.calendar import CalendarQuery
from chamberlain.domain.contacts import ContactQuery
from chamberlain.domain.handles import HandleKind, handle_kind
from chamberlain.domain.mail import Folder, FolderRole, MailQuery, MessageSummary, message_key
from chamberlain.domain.text import shorten
from chamberlain.domain.timefmt import parse, ts
from chamberlain.limits import FIND_MAIL_DAYS, SUMMARY_MAX
from chamberlain.memory import refs, repo
from chamberlain.memory.cards import CardService
from chamberlain.memory.facts import find_facts
from chamberlain.memory.retrieval import (
    SNAPSHOT_MAX,
    Snapshot,
    first_page,
    next_page,
    one_line,
    query_hash,
)
from chamberlain.ports.mail import MailPort
from chamberlain.ports.page import Gap, Page
from chamberlain.schema.envelope import ContentKind, CoverageGap
from chamberlain.schema.errors import ChamberlainError, ErrorCode
from chamberlain.schema.tools import FindRequest, FindResponse, FindScope, Hit, MailDisposition

_SOFT_FAILURES = frozenset(
    {ErrorCode.SOURCE_UNAVAILABLE, ErrorCode.SOURCE_BUSY, ErrorCode.SOURCE_STALE}
)
_MAX_MATCHES = 1000
_PENDING_SEARCH_PAGES = 5


def find(ctx: Context, request: FindRequest) -> Result:
    if request.pending_only and (
        request.scope is not FindScope.MAIL
        or request.source is None
        or request.query is not None
        or request.within is not None
        or request.unread is not None
        or request.folder not in (None, FolderRole.SENT)
    ):
        raise ChamberlainError(
            ErrorCode.REQUEST_INVALID,
            "Pending mail needs a source and its incoming or sent batch.",
            fix="Use the mail search offered by start or next.",
            field="pending_only",
        )
    qhash = query_hash("find", request)
    if request.cursor is not None:
        page = next_page(ctx, "find", qhash, request.cursor, request.limit)
    else:
        snapshot = _within(ctx, request) if request.within else _gather(ctx, request)
        page = first_page(ctx, "find", qhash, snapshot, request.limit)
    return Result(FindResponse(hits=page.hits), coverage=page.coverage)


def _gather(ctx: Context, request: FindRequest) -> Snapshot:
    match request.scope:
        case FindScope.CARDS:
            return _cards(ctx, request)
        case FindScope.STORED:
            return _stored(ctx, request)
        case FindScope.GRANTS:
            return _grants(ctx, request)
        case FindScope.OPERATIONS:
            return _operations(ctx, request)
        case FindScope.MAIL:
            return _mail(ctx, request)
        case FindScope.CALENDAR:
            return _calendar(ctx, request)
        case FindScope.CONTACTS:
            return _contacts(ctx, request)
        case FindScope.FACTS:
            return find_facts(ctx, request)


def _in_window(request: FindRequest, when: str) -> bool:
    if request.since is not None and when < ts(request.since):
        return False
    return request.until is None or when <= ts(request.until)


def _cards(ctx: Context, request: FindRequest) -> Snapshot:
    hits: list[Hit] = []
    for row in repo.search(
        ctx.db, "cards", request.query, SNAPSHOT_MAX, card_state=request.state or "open"
    ):
        if not _in_window(request, str(row["updated_at"])):
            continue
        handle = str(row["handle"])
        hits.append(
            Hit(
                handle=handle,
                kind="card",
                when=parse(str(row["updated_at"])),
                summary=_card_summary(ctx, row),
                content=one_line(str(row["title"]), ContentKind.STORED_TEXT, handle),
            )
        )
    return Snapshot(hits=tuple(hits))


_SHOWN_ACTIONS = 3


def _card_summary(ctx: Context, row: repo.Row) -> str:
    """State, version and up to three open actions with due dates, within SUMMARY_MAX."""
    base = f"{row['state']} card, version {row['version']}"
    actions = repo.open_actions(ctx.db, str(row["handle"]))
    if not actions:
        return base
    parts: list[str] = []
    for action in actions[:_SHOWN_ACTIONS]:
        due = action["due_at"]
        title = " ".join(str(action["title"]).split())[:40]
        if due is not None:
            day = parse(str(due))
            title += f" (due {day.day} {day:%b})"
        parts.append(title)
    more = len(actions) - len(parts)
    text = f"{base}; open: " + "; ".join(parts) + (f"; +{more} more" if more else "")
    return shorten(text, SUMMARY_MAX)


_STORED: tuple[tuple[str, str, str, str], ...] = (
    ("artifacts", "artifact", "reason", "{kind}, {size} bytes"),
    ("evidence", "evidence", "text", "evidence"),
    ("notes", "note", "text", "note"),
)
"""Per stored table: its `find` kind, the column shown, and the summary template."""


def _stored(ctx: Context, request: FindRequest) -> Snapshot:
    found: list[tuple[str, Hit]] = []
    for table, kind, column, summary in _STORED:
        for row in repo.search(ctx.db, table, request.query, SNAPSHOT_MAX):
            handle = str(row["handle"])
            hit = Hit(
                handle=handle,
                kind=kind,
                when=parse(str(row["created_at"])),
                summary=summary.format_map(row),
                content=one_line(str(row[column]), ContentKind.STORED_TEXT, handle),
            )
            if _in_window(request, str(row["created_at"])):
                found.append((str(row["created_at"]), hit))
    found.sort(key=lambda pair: (pair[0], pair[1].handle), reverse=True)
    return Snapshot(hits=tuple(hit for _, hit in found[:SNAPSHOT_MAX]))


def _grants(ctx: Context, request: FindRequest) -> Snapshot:
    hits = tuple(
        Hit(
            handle=str(row["handle"]),
            kind="grant",
            when=parse(str(row["proposed_at"])),
            summary=f"{row['kind']} grant, {row['state']}",
            content=one_line(str(row["title"]), ContentKind.STORED_TEXT, str(row["handle"])),
        )
        for row in repo.search(ctx.db, "grants", request.query, SNAPSHOT_MAX)
        if _in_window(request, str(row["proposed_at"]))
    )
    return Snapshot(hits=hits)


def _operations(ctx: Context, request: FindRequest) -> Snapshot:
    hits = tuple(
        Hit(
            handle=str(row["handle"]),
            kind="operation",
            when=parse(str(row["created_at"])),
            summary=f"{row['kind']}, {row['state']}",
        )
        for row in repo.search(ctx.db, "operations", request.query, SNAPSHOT_MAX)
        if _in_window(request, str(row["created_at"]))
    )
    return Snapshot(hits=hits)


def _sources(request: FindRequest, known: list[str]) -> list[str]:
    if request.source is not None:
        return [request.source]
    if not known:
        raise ChamberlainError(ErrorCode.SOURCE_NOT_CONFIGURED, "No source of that kind is set up.")
    return known


def _gap(source: str, reason: str) -> CoverageGap:
    return CoverageGap(source=source, reason=reason)


def _limit_gap(source: str) -> CoverageGap:
    return _gap(source, "More matches exist than can be listed; narrow the search.")


def _source_snapshot(found: list[tuple[str, Hit]], gaps: list[CoverageGap]) -> Snapshot:
    for source in sorted({source for source, _ in found[SNAPSHOT_MAX:]}):
        gap = _limit_gap(source)
        if gap not in gaps:
            gaps.append(gap)
    return Snapshot(
        hits=tuple(hit for _, hit in found[:SNAPSHOT_MAX]),
        gaps=tuple(gaps),
        incomplete=bool(gaps),
    )


def _port_gaps(source: str, gaps: tuple[Gap, ...], more: bool) -> list[CoverageGap]:
    """Harness-written gaps: a port's own reason is remote-adjacent text and stays out (E-8)."""
    found = [_gap(g.source, "The source could not look at everything.") for g in gaps]
    if more and not found:
        found.append(_limit_gap(source))
    return found


def _over_sources[Item: BaseModel, Details](
    request: FindRequest,
    known: Iterable[str],
    read: Callable[[str], tuple[Page[Item], Details] | None],
    gaps: list[CoverageGap],
) -> Iterable[tuple[str, Page[Item], Details]]:
    for source in _sources(request, sorted(known)):
        try:
            result = read(source)
        except ChamberlainError as error:
            if error.code not in _SOFT_FAILURES:
                raise
            gaps.append(_gap(source, "The source did not answer; nothing was changed."))
            continue
        if result is not None:
            page, details = result
            gaps.extend(_port_gaps(source, page.gaps, page.cursor is not None))
            yield source, page, details


def _mail(ctx: Context, request: FindRequest) -> Snapshot:
    found: list[tuple[str, Hit]] = []
    gaps: list[CoverageGap] = []

    def read(source: str) -> tuple[Page[MessageSummary], dict[str, Folder]] | None:
        port = ctx.sources.mail_port(source)
        pending = (
            pending_mail_keys(
                ctx.db,
                source,
                request.folder is FolderRole.SENT,
                ts(request.since) if request.since else None,
                ts(request.until) if request.until else None,
                SNAPSHOT_MAX + 1,
            )
            if request.pending_only
            else None
        )
        if pending == {}:
            return None
        folders = {folder.id: folder for folder in port.folders(source)}
        folder_id = None
        if request.folder is not None:
            folder_id = next((f.id for f in folders.values() if f.role is request.folder), None)
            if folder_id is None:
                gaps.append(_gap(source, "The source has no folder with that role."))
                return None
        if pending is not None:
            return _pending_mail_page(port, source, folder_id, pending), folders
        query = MailQuery(
            folder_id=folder_id,
            text=request.query,
            since=request.since or ctx.clock.now() - timedelta(days=FIND_MAIL_DAYS),
            until=request.until,
            unread=request.unread,
            limit=SNAPSHOT_MAX,
        )
        return port.search(source, query), folders

    for source, page, folders in _over_sources(request, ctx.sources.daily_mail(), read, gaps):
        if ctx.rehearsal:
            gaps.append(_gap(source, "This rehearsal reads the Thunderbird cache."))
        # One hit per message: copies in several folders share a Message-ID (P-7).
        copies: dict[str, list[MessageSummary]] = {}
        for item in page.items:
            copies.setdefault(message_key(item.internet_message_id, item.locator), []).append(item)
        shown = [_representative(group, folders) for group in copies.values()]
        handles = refs.remember_many(
            ctx.db,
            ctx.clock,
            HandleKind.MESSAGE,
            source,
            ((item.locator, item.internet_message_id) for item in shown),
        )
        keys = {item.locator: message_key(item.internet_message_id, item.locator) for item in shown}
        tracking = repo.mail_tracking(ctx.db, source, list(keys.values()))
        for item in shown:
            handle = handles[item.locator]
            key = keys[item.locator]
            group = copies[key]
            flags = "unread" if any(c.unread for c in group) else "read"
            if item.has_attachments:
                flags += ", with attachments"
            tracked = tracking.get(key)
            card = None if tracked is None else tracked["card"]
            disposition: MailDisposition | None = None
            if tracked is not None:
                disposition = cast(MailDisposition | None, tracked["disposition"])
                if not tracked["triaged"]:
                    disposition = "pending"
            if tracked is not None and card is not None and disposition == "pending":
                flags += f"; may belong to card {card}: {tracked['title'][:50]}"
            names = _folder_names(group, folders)
            line = f"{item.sender.address}: {item.subject}"
            if len(names) > 1:
                line += f" [{', '.join(names)}]"
            found.append(
                (
                    source,
                    Hit(
                        handle=handle,
                        kind="message",
                        when=item.date,
                        summary=flags[:160],
                        content=one_line(line, ContentKind.MAIL_LINE, handle),
                        suggested_card=card if disposition == "pending" else None,
                        disposition=disposition,
                    ),
                )
            )
    found.sort(
        key=lambda pair: (ts(pair[1].when) if pair[1].when else "", pair[1].handle), reverse=True
    )
    return _source_snapshot(found, gaps)


def _pending_mail_page(
    port: MailPort, source: str, folder: str | None, pending: dict[str, str]
) -> Page[MessageSummary]:
    """Read the tracked date window, skipping decided history before the snapshot cap. Arrival
    is stored to the second, so the window runs a second past the last one."""
    query = MailQuery(
        folder_id=folder,
        since=parse(min(pending.values())),
        until=parse(max(pending.values())) + timedelta(seconds=1),
        limit=SNAPSHOT_MAX,
    )
    matched: set[str] = set()
    items: list[MessageSummary] = []
    gaps: tuple[Gap, ...] = ()
    cursor = None
    for _ in range(_PENDING_SEARCH_PAGES):
        page = port.search(source, query, cursor)
        gaps = page.gaps or gaps
        for item in page.items:
            key = message_key(item.internet_message_id, item.locator)
            if key in pending:
                items.append(item)
                matched.add(key)
        cursor = page.cursor
        if cursor is None or len(matched) >= min(len(pending), SNAPSHOT_MAX):
            break
    if len(matched) != len(pending) or len(matched) > SNAPSHOT_MAX:
        gaps += (Gap(source=source, reason="Some pending mail was not listed."),)
    return Page(items=tuple(items), gaps=gaps, complete=not gaps)


def _representative(group: list[MessageSummary], folders: dict[str, Folder]) -> MessageSummary:
    """The inbox copy when there is one, else the first listed."""
    for item in group:
        folder = folders.get(item.folder_id)
        if folder is not None and folder.role is FolderRole.INBOX:
            return item
    return group[0]


def _folder_names(group: list[MessageSummary], folders: dict[str, Folder]) -> list[str]:
    names: list[str] = []
    for item in group:
        folder = folders.get(item.folder_id)
        name = folder.name if folder is not None else item.folder_id
        if name not in names:
            names.append(name)
    return names


def _calendar(ctx: Context, request: FindRequest) -> Snapshot:
    start = request.since or ctx.clock.now()
    end = request.until or start + timedelta(days=30)
    query = CalendarQuery(start=start, end=end, text=request.query, limit=250)
    found: list[tuple[str, Hit]] = []
    gaps: list[CoverageGap] = []
    for source, page, _ in _over_sources(
        request,
        ctx.sources.daily_calendars(),
        lambda source: (ctx.sources.calendar_port(source).events(source, query), None),
        gaps,
    ):
        handles = refs.remember_many(
            ctx.db,
            ctx.clock,
            HandleKind.CALENDAR_EVENT,
            source,
            ((item.locator, None) for item in page.items),
        )
        for item in page.items:
            handle = handles[item.locator]
            found.append(
                (
                    source,
                    Hit(
                        handle=handle,
                        kind="calendar_event",
                        when=item.fields.start,
                        summary=item.status.value + (", repeats" if item.series_locator else ""),
                        content=one_line(item.fields.title, ContentKind.CALENDAR_LINE, handle),
                    ),
                )
            )
    found.sort(key=lambda pair: (pair[1].when or start, pair[1].handle))
    return _source_snapshot(found, gaps)


def _contacts(ctx: Context, request: FindRequest) -> Snapshot:
    if not request.query:
        raise ChamberlainError(
            ErrorCode.REQUEST_INVALID,
            "Searching contacts needs a query.",
            fix="Give the name or address to look for in query.",
            field="query",
        )
    query = ContactQuery(text=request.query, limit=50)
    found: list[tuple[str, Hit]] = []
    gaps: list[CoverageGap] = []
    for source, page, _ in _over_sources(
        request,
        ctx.sources.daily_contacts(),
        lambda source: (ctx.sources.contacts_port(source).search(source, query), None),
        gaps,
    ):
        handles = refs.remember_many(
            ctx.db,
            ctx.clock,
            HandleKind.CONTACT,
            source,
            ((item.locator, None) for item in page.items),
        )
        for item in page.items:
            handle = handles[item.locator]
            first = item.emails[0] if item.emails else ""
            found.append(
                (
                    source,
                    Hit(
                        handle=handle,
                        kind="contact",
                        summary="contact",
                        content=one_line(f"{item.name} {first}", ContentKind.CONTACT, handle),
                    ),
                )
            )
    return _source_snapshot(found, gaps)


# --- searching inside one handle (T-8) ----------------------------------------------------


def _within(ctx: Context, request: FindRequest) -> Snapshot:
    if not request.query:
        raise ChamberlainError(
            ErrorCode.REQUEST_INVALID,
            "Searching inside a handle needs a query.",
            fix="Give the text to look for in query.",
            field="query",
        )
    handle = request.within or ""
    kind = handle_kind(handle)
    gaps: list[CoverageGap] = []
    if kind is HandleKind.CARD:
        view = CardService(ctx.db, ctx.clock).view(handle)
        text = "\n".join((view.title, view.goal, view.position, view.rules))
        content_kind = ContentKind.STORED_TEXT
    elif kind is HandleKind.ARTIFACT:
        text = ctx.services.artifacts.read_bytes(handle).decode("utf-8", errors="replace")
        content_kind = ContentKind.STORED_TEXT
    elif kind is HandleKind.MESSAGE:
        source, locator = refs.locate(ctx.db, handle)
        text = ctx.sources.mail_port(source).read(source, locator).body_text
        content_kind = ContentKind.MAIL_BODY
    else:
        raise ChamberlainError(
            ErrorCode.REQUEST_WRONG_KIND,
            "You can search inside a card, a stored item or a message.",
            field="within",
        )
    needle = request.query.casefold()
    hits: list[Hit] = []
    offset = 0
    for line in text.split("\n"):
        if needle in line.casefold():
            if len(hits) >= _MAX_MATCHES:
                raise ChamberlainError(
                    ErrorCode.REQUEST_TOO_LARGE,
                    "Too many lines match.",
                    fix="Search for something more specific.",
                    field="query",
                )
            hits.append(
                Hit(
                    handle=handle,
                    kind="match",
                    offset=offset,
                    content=one_line(line, content_kind, handle),
                )
            )
        offset += len(line) + 1
    return Snapshot(hits=tuple(hits), gaps=tuple(gaps))
