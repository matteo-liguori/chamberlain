"""The open cards and filing destinations shown with new mail (T-7a)."""

import logging

from chamberlain.app.context import Context, Result
from chamberlain.domain.canonical import sha256_text
from chamberlain.domain.mail import FolderRole
from chamberlain.limits import GUIDANCE_REPLY_CHARS, MAX_REPLY_CHARS, PAGE_CHARS
from chamberlain.memory.index import open_cards_index
from chamberlain.memory.retrieval import load_cursor, one_line, store_cursor
from chamberlain.schema.base import Model, ToolName
from chamberlain.schema.envelope import ContentKind, Coverage, CoverageGap, NextStep, ok_reply
from chamberlain.schema.errors import ChamberlainError, ErrorCode
from chamberlain.schema.safelog import log_failure
from chamberlain.schema.tools import CardLine, FilingFolder, NextResponse, TriageIndex

log = logging.getLogger("chamberlain.attention")

_QUESTION = sha256_text("mail-triage")
_CURSOR_PLACEHOLDER = "cur0000000000000000"


class TriageSnapshot(Model):
    cards: tuple[CardLine, ...]
    folders: tuple[FilingFolder, ...]
    gaps: tuple[CoverageGap, ...]

    @property
    def total(self) -> int:
        return len(self.cards) + len(self.folders)


def gather(ctx: Context) -> TriageSnapshot:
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
            line = FilingFolder(
                source=source,
                id=folder.id,
                role=role,
                content=one_line(
                    folder.path.strip("/") or folder.name, ContentKind.MAIL_FOLDER, source
                ),
            )
            if len(line.model_dump_json()) > PAGE_CHARS:
                if not gaps or gaps[-1].source != source:
                    gaps.append(
                        CoverageGap(source=source, reason="A filing folder ID is too long.")
                    )
                continue
            folders.append(line)
    return TriageSnapshot(cards=open_cards_index(ctx), folders=tuple(folders), gaps=tuple(gaps))


def first_page(
    ctx: Context, data: TriageIndex, steps: tuple[NextStep, ...], snapshot: TriageSnapshot
) -> Result | None:
    count = _fit(data, steps, snapshot, 0)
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
    return _page(data, (), snapshot, offset, count, cursor_id)


def _fit(
    data: TriageIndex, steps: tuple[NextStep, ...], snapshot: TriageSnapshot, offset: int
) -> int | None:
    def size(count: int) -> int:
        page = _page(data, steps, snapshot, offset, count, _CURSOR_PLACEHOLDER)
        reply = ok_reply(page.data, coverage=page.coverage, next_steps=page.next)
        return len(reply.model_dump_json(exclude_none=True))

    budget = MAX_REPLY_CHARS - GUIDANCE_REPLY_CHARS
    count = 0
    if size(0) > MAX_REPLY_CHARS:
        return None
    for candidate in range(1, snapshot.total - offset + 1):
        # Leave room for the guidance that tells the agent how to use this index.
        if size(candidate) > budget:
            break
        count = candidate
    return count


def _page(
    data: TriageIndex,
    steps: tuple[NextStep, ...],
    snapshot: TriageSnapshot,
    offset: int,
    count: int,
    cursor_id: str,
) -> Result:
    end = offset + count
    n_cards = len(snapshot.cards)
    folder_start, folder_end = max(0, offset - n_cards), max(0, end - n_cards)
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
                why="Read the remaining open cards and filing folders before triaging mail.",
            ),
            *steps,
        )
    return Result(
        data.model_copy(
            update={
                "open_cards": snapshot.cards[offset:end],
                "more_cards": max(0, n_cards - end),
                "folders": snapshot.folders[folder_start:folder_end],
                "more_folders": len(snapshot.folders) - folder_end,
            }
        ),
        coverage=coverage,
        next=steps,
    )
