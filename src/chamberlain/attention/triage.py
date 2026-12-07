"""The open cards and filing destinations shown with new mail (T-7a)."""

import json
import logging
from collections.abc import Collection
from itertools import groupby

from pydantic import ValidationError

from chamberlain.app.context import Context, Result
from chamberlain.attention import repo
from chamberlain.attention.owner_rules import INLINE_MAX, OUTSIDE_BUDGET, WHERE_WHEN
from chamberlain.attention.rules import Rule
from chamberlain.domain.canonical import sha256_text
from chamberlain.domain.mail import FolderRole
from chamberlain.domain.timefmt import local_date, parse, ts
from chamberlain.limits import GUIDANCE_REPLY_CHARS, MAX_REPLY_CHARS
from chamberlain.memory.index import open_cards_index
from chamberlain.memory.retrieval import load_cursor, store_cursor
from chamberlain.runs.dispatch import session_zone
from chamberlain.schema.base import Model, ToolName
from chamberlain.schema.envelope import (
    Content,
    ContentKind,
    Coverage,
    CoverageGap,
    NextStep,
    ok_reply,
)
from chamberlain.schema.errors import ChamberlainError, ErrorCode
from chamberlain.schema.safelog import log_failure
from chamberlain.schema.tools import (
    FilingFolder,
    FolderGroup,
    NextResponse,
    TriageIndex,
    TriageRule,
)
from chamberlain.store.db import transaction

log = logging.getLogger("chamberlain.attention")

_QUESTION = sha256_text("mail-triage")
_CURSOR_PLACEHOLDER = "cur0000000000000000"
TRIAGE_RULE_IDS = frozenset({"mail.unmatched", "owner.mail"})
_RULE_ORDER = ("mail.unmatched", "owner.mail")
_RULE_PART_CHARS = 900
_FOLDER_LINE_MAX = 300
INDEX_RULE = "triage.index"
"""Ledger rule id under which a delivered index is remembered, with its digest as the scope."""


class TriageSnapshot(Model):
    rules: tuple[TriageRule, ...] = ()
    cards: tuple[str, ...]
    folders: tuple[FilingFolder, ...]
    gaps: tuple[CoverageGap, ...]
    digest: str = ""
    """Identifies the cards and folders, to tell an unchanged list from a changed one."""
    unchanged_since: str | None = None
    note: str | None = None
    """Set when the cards and folders are left out because an earlier session got them."""

    @property
    def total(self) -> int:
        return len(self.rules) + len(self.cards) + len(self.folders)


def parts_of(text: str, size: int = _RULE_PART_CHARS) -> list[str]:
    """Split long private instructions into page-sized pieces, preserving their wording."""
    result: list[str] = []
    while len(text) > size:
        boundary = text.rfind("\n", size // 2, size)
        end = boundary + 1 if boundary >= 0 else size
        result.append(text[:end])
        text = text[end:]
    result.append(text)
    return result


def _rules(effective_rules: tuple[Rule, ...]) -> tuple[TriageRule, ...]:
    effective = {r.id: r for r in effective_rules}
    lines: list[TriageRule] = []
    for rule_id in _RULE_ORDER:
        rule = effective.get(rule_id)
        if rule is None:
            continue
        parts = parts_of(rule.text)
        lines.extend(
            TriageRule(id=rule.id, version=rule.version, part=i, parts=len(parts), text=text)
            for i, text in enumerate(parts, 1)
        )
    return tuple(lines)


def reserve(effective: tuple[Rule, ...], tool: str, kinds: Collection[str]) -> int:
    """Characters to leave free for the owner's groups that ride in the guidance of this reply.

    A group rides only where `WHERE_WHEN` says: on its tool, or with its event among the work."""

    def rides(rule_id: str) -> bool:
        when = WHERE_WHEN[rule_id.removeprefix("owner.")]
        return when.get("event") in kinds or when.get("tool") == tool

    return sum(
        len(r.text) + 40 * (len(r.text) // 500 + 1)
        for r in effective
        if r.id in OUTSIDE_BUDGET and len(r.text) <= INLINE_MAX and rides(r.id)
    )


def gather(ctx: Context, effective: tuple[Rule, ...]) -> TriageSnapshot:
    folders: list[FilingFolder] = []
    gaps: list[CoverageGap] = []
    for source in ctx.sources.daily_mail():
        try:
            found = ctx.sources.mail_port(source).folders(source)
        except Exception:
            log_failure(log, "listing filing folders for %s failed", source)
            found = []
        if not found:
            gaps.append(CoverageGap(source=source, reason="Could not list filing folders."))
            continue
        used: set[str] = set()
        for folder in sorted(found, key=lambda f: (f.path.casefold(), f.id)):
            role = folder.role
            if role not in (FolderRole.ARCHIVE, FolderRole.OTHER) or (
                role is FolderRole.OTHER and folder.system
            ):
                continue
            if folder.id in used:
                continue
            used.add(folder.id)
            path = " ".join((folder.path.strip("/") or folder.name).split())
            line = FilingFolder(source=source, line=f"{folder.id} | {path}")
            if len(line.line) > _FOLDER_LINE_MAX:
                if not gaps or gaps[-1].source != source:
                    gaps.append(
                        CoverageGap(source=source, reason="A filing folder ID is too long.")
                    )
                continue
            folders.append(line)
    cards = open_cards_index(ctx)
    return TriageSnapshot(
        rules=_rules(effective),
        cards=cards,
        folders=tuple(folders),
        gaps=tuple(gaps),
        digest=sha256_text(json.dumps([cards, [f.line for f in folders]]))[:16],
    )


def unchanged_since(ctx: Context, session: str, snapshot: TriageSnapshot) -> TriageSnapshot:
    """Leave out the cards and folders an earlier session got today, unchanged (T-7a).

    The first session to see this list records when. Later sessions of the same local day
    get a one-line note instead, and the note keeps that first time."""
    zone = session_zone(ctx, session)
    today = local_date(ctx.clock.now(), zone)
    seen = [
        row["delivered_at"]
        for row in ctx.db.execute(
            "SELECT delivered_at FROM guidance_deliveries WHERE rule_id = ? AND scope_key = ? "
            "ORDER BY delivered_at",
            (INDEX_RULE, snapshot.digest),
        )
        if local_date(parse(row["delivered_at"]), zone) == today
    ]
    if not seen or not snapshot.digest:
        return snapshot
    at = parse(seen[0]).astimezone(zone).strftime("%H:%M")
    note = (
        f"open cards and folders unchanged since {at} today; ask with full_index to list them again"
    )
    return snapshot.model_copy(
        update={"cards": (), "folders": (), "unchanged_since": seen[0], "note": note}
    )


def record_index(ctx: Context, session: str, snapshot: TriageSnapshot) -> None:
    """Remember that this session was given the list (or the note standing for it)."""
    when = snapshot.unchanged_since or ts(ctx.clock.now())
    with transaction(ctx.db):
        repo.record_delivery(ctx.db, session, INDEX_RULE, 1, snapshot.digest, when)


def first_page(
    ctx: Context,
    data: TriageIndex,
    steps: tuple[NextStep, ...],
    snapshot: TriageSnapshot,
    reserved: int = 0,
) -> Result | None:
    count = _fit(data, steps, snapshot, 0, reserved)
    if count is None:
        return None
    cursor_id = (
        store_cursor(ctx, ToolName.NEXT, _QUESTION, snapshot) if count < snapshot.total else ""
    )
    return _page(data, steps, snapshot, 0, count, cursor_id)


def continue_page(ctx: Context, cursor: str, remaining: int) -> Result:
    cursor_id, offset, snapshot = load_cursor(ctx, ToolName.NEXT, _QUESTION, cursor, TriageSnapshot)
    if offset >= snapshot.total:
        raise ChamberlainError(ErrorCode.REQUEST_BAD_CURSOR, "That cursor is past the end.")
    data = NextResponse(remaining=remaining)
    count = _fit(data, (), snapshot, offset)
    if not count:
        raise ChamberlainError(ErrorCode.REPLY_TOO_LARGE, "The triage index could not be paged.")
    page = _page(data, (), snapshot, offset, count, cursor_id)
    if ctx.session is not None and page.coverage is not None and page.coverage.complete:
        record_index(ctx, ctx.session, snapshot)
    return page


def _fit(
    data: TriageIndex,
    steps: tuple[NextStep, ...],
    snapshot: TriageSnapshot,
    offset: int,
    reserved: int = 0,
) -> int | None:
    def size(count: int) -> int:
        try:
            page = _page(data, steps, snapshot, offset, count, _CURSOR_PLACEHOLDER)
        except ValidationError:
            return MAX_REPLY_CHARS + 1  # one source's folder lines would exceed a content block
        reply = ok_reply(page.data, coverage=page.coverage, next_steps=page.next)
        return reply.size()

    budget = MAX_REPLY_CHARS - GUIDANCE_REPLY_CHARS - reserved
    count = 0
    if size(0) > MAX_REPLY_CHARS:
        return None
    for candidate in range(1, snapshot.total - offset + 1):
        # Leave room for the guidance that tells the agent how to use this index.
        if size(candidate) > budget:
            break
        count = candidate
    if count == 0 and snapshot.total > offset and size(1) <= MAX_REPLY_CHARS:
        count = 1  # a page of one is better than none; the guidance degrades to fit
    return count


def _grouped(rows: tuple[FilingFolder, ...]) -> tuple[FolderGroup, ...]:
    return tuple(
        FolderGroup(
            source=source,
            content=Content(
                origin=source,
                kind=ContentKind.MAIL_FOLDER,
                text="\n".join(r.line for r in group),
            ),
        )
        for source, group in groupby(rows, key=lambda r: r.source)
    )


def _page(
    data: TriageIndex,
    steps: tuple[NextStep, ...],
    snapshot: TriageSnapshot,
    offset: int,
    count: int,
    cursor_id: str,
) -> Result:
    end = offset + count
    n_rules = len(snapshot.rules)
    folder_offset = n_rules + len(snapshot.cards)

    def part[T](rows: tuple[T, ...], base: int) -> tuple[T, ...]:
        return rows[max(0, offset - base) : max(0, end - base)]

    cursor = f"{cursor_id}.{end}" if end < snapshot.total else None
    coverage = Coverage(
        complete=cursor is None and not snapshot.gaps,
        returned=count,
        total=snapshot.total if not snapshot.gaps else None,
        gaps=snapshot.gaps,
        cursor=cursor,
    )
    if cursor is not None:
        steps = (
            NextStep(
                tool=ToolName.NEXT,
                args={"cursor": cursor},
                why="Read the remaining rules, open cards and filing folders before deciding.",
            ),
            *steps,
        )
    return Result(
        data.model_copy(
            update={
                "triage_rules": part(snapshot.rules, 0),
                "more_rule_parts": max(0, n_rules - end),
                "open_cards": part(snapshot.cards, n_rules) or None,
                "more_cards": min(len(snapshot.cards), max(0, folder_offset - end)),
                "folders": _grouped(part(snapshot.folders, folder_offset)) or None,
                "index_unchanged": snapshot.note if offset == 0 else None,
                "more_folders": min(len(snapshot.folders), max(0, snapshot.total - end)),
            }
        ),
        coverage=coverage,
        next=steps,
    )
