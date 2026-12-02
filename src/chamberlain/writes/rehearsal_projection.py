"""Read and page the copy-only view of the committed rehearsal journal."""

import json
import sqlite3
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field
from datetime import datetime

from pydantic import BaseModel, Field, TypeAdapter

from chamberlain.domain.canonical import sha256_text
from chamberlain.domain.intents import WriteIntent
from chamberlain.domain.operations import ProviderReceipt
from chamberlain.domain.timefmt import parse
from chamberlain.ports.page import Gap, Page
from chamberlain.schema.base import Model
from chamberlain.schema.errors import ChamberlainError, ErrorCode

_INTENT: TypeAdapter[WriteIntent] = TypeAdapter(WriteIntent)
_REFS: TypeAdapter[dict[str, str]] = TypeAdapter(dict[str, str])
_CURSOR_TAG = "rehearsal."
_PROVIDER_PAGES_PER_READ = 4


@dataclass(frozen=True)
class Change:
    sequence: int
    operation: str
    at: datetime
    intent: WriteIntent
    refs: dict[str, str]
    receipt: ProviderReceipt

    @property
    def synthetic_locator(self) -> str:
        return f"rehearsal:{self.operation}"


def history(db: sqlite3.Connection, source: str) -> list[Change]:
    """Read confirmed simulations only. Operation payloads outlive the 24-hour copy."""
    rows = db.execute(
        "SELECT r.id, r.operation, r.at, r.receipt_json, o.intent_json, o.refs_json "
        "FROM rehearsal_writes r JOIN operations o ON r.operation = o.handle "
        "WHERE r.source = ? AND o.state = 'confirmed' AND o.intent_json IS NOT NULL ORDER BY r.id",
        (source,),
    )
    return [
        Change(
            int(row["id"]),
            str(row["operation"]),
            parse(str(row["at"])),
            _INTENT.validate_json(str(row["intent_json"])),
            _REFS.validate_json(str(row["refs_json"] or "{}")),
            ProviderReceipt.model_validate_json(str(row["receipt_json"])),
        )
        for row in rows
    ]


def changes_by_locator(
    db: sqlite3.Connection, source: str, locators: Callable[[Change], Iterable[str]]
) -> dict[str, list[Change]]:
    """The simulated changes, oldest first, grouped under each locator they touch."""
    projected: dict[str, list[Change]] = {}
    for change in history(db, source):
        for locator in locators(change):
            projected.setdefault(locator, []).append(change)
    return projected


def no_provider_write() -> ChamberlainError:
    return ChamberlainError(
        ErrorCode.CAPABILITY_UNSUPPORTED,
        "Connector writes and verification are unavailable in a rehearsal.",
    )


def missing(item: str) -> ChamberlainError:
    return ChamberlainError(ErrorCode.REQUEST_UNKNOWN_HANDLE, f"That {item} is not there.")


class _Cursor(Model):
    query: str
    projection: int = Field(default=0, ge=0)
    provider: str | None = None
    consumed: int = Field(default=0, ge=0)
    provider_done: bool = False


def _position(scope: str, cursor: str | None) -> _Cursor:
    if cursor is None:
        return _Cursor(query=scope)
    try:
        if not cursor.startswith(_CURSOR_TAG):
            raise ValueError
        result = _Cursor.model_validate_json(cursor[len(_CURSOR_TAG) :])
        if result.query != scope:
            raise ValueError
    except ValueError:
        raise ChamberlainError(
            ErrorCode.REQUEST_BAD_CURSOR, "The rehearsal view changed. Start the search again."
        ) from None
    return result


@dataclass
class _Stream[T: BaseModel]:
    fetch: Callable[[str | None], Page[T]]
    shadowed: Callable[[T], bool]
    cursor: str | None
    consumed: int
    done: bool
    gaps: list[Gap] = field(default_factory=lambda: list[Gap]())
    _count: int = 0
    _items: list[T] = field(default_factory=lambda: list[T]())
    _following: str | None = None

    def peek(self) -> T | None:
        while not self.done:
            if not self._items:
                if self._count == _PROVIDER_PAGES_PER_READ:
                    return None
                page = self.fetch(self.cursor)
                self._count += 1
                self.gaps.extend(page.gaps)
                self._items = [item for item in page.items if not self.shadowed(item)]
                self._following = page.cursor
            if self.consumed < len(self._items):
                return self._items[self.consumed]
            self._advance()
        return None

    def consume(self) -> None:
        self.consumed += 1
        if self.consumed == len(self._items):
            self._advance()

    def _advance(self) -> None:
        self.done = self._following is None
        self.cursor = self._following
        self.consumed = 0
        self._items = []


def merged_page[T: BaseModel](
    page_type: type[Page[T]],
    source: str,
    query: Model,
    cursor: str | None,
    limit: int,
    revision: int,
    projected: Sequence[T],
    fetch: Callable[[str | None], Page[T]],
    shadowed: Callable[[T], bool],
    order: Callable[[T], tuple[datetime, str]],
    *,
    descending: bool = False,
) -> Page[T]:
    """Merge sorted simulated results with ordinary source pages, preserving gaps."""
    scope = sha256_text(json.dumps((source, query.model_dump_json(), revision)))
    current = _position(scope, cursor)
    stream = _Stream(fetch, shadowed, current.provider, current.consumed, current.provider_done)
    local = sorted(projected, key=order, reverse=descending)
    index = current.projection
    if index > len(local):
        raise ChamberlainError(
            ErrorCode.REQUEST_BAD_CURSOR, "The rehearsal cursor is past the end."
        )
    result: list[T] = []
    while len(result) < limit:
        live = stream.peek()
        if live is None and not stream.done:
            break  # Read another bounded batch of source pages on the next call.
        overlay = local[index] if index < len(local) else None
        if overlay is not None and (
            live is None
            or (order(overlay) > order(live) if descending else order(overlay) < order(live))
        ):
            result.append(overlay)
            index += 1
        elif live is not None:
            result.append(live)
            stream.consume()
        else:
            break
    more = not stream.done or index < len(local)
    gaps = tuple(dict.fromkeys(stream.gaps))
    return page_type(
        items=tuple(result),
        cursor=(
            _CURSOR_TAG
            + _Cursor(
                query=scope,
                projection=index,
                provider=stream.cursor,
                consumed=stream.consumed,
                provider_done=stream.done,
            ).model_dump_json()
            if more
            else None
        ),
        complete=not more and not gaps,
        gaps=gaps,
    )
