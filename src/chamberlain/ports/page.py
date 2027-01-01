"""A page of connector results with honest coverage."""

from collections.abc import Callable, Iterable, Iterator
from typing import Self

from pydantic import BaseModel, model_validator

from chamberlain.schema.base import Model, SourceId


class Gap(Model):
    """Something the connector could not look at."""

    source: SourceId
    reason: str
    narrow: bool = False
    """True when asking for a smaller time window would let the connector finish."""
    resumes: bool = False
    """True when the page's cursor carries on from here, so following it misses nothing."""


class Page[ItemT: BaseModel](Model):
    items: tuple[ItemT, ...] = ()
    cursor: str | None = None
    complete: bool = True
    """True only when nothing was left unseen and there is no further page."""
    gaps: tuple[Gap, ...] = ()

    @classmethod
    def of(
        cls, items: Iterable[ItemT], cursor: str | None = None, gaps: Iterable[Gap] = ()
    ) -> Self:
        """A page that is complete exactly when it has no cursor and no gaps."""
        gaps = tuple(gaps)
        return cls(
            items=tuple(items), cursor=cursor, complete=cursor is None and not gaps, gaps=gaps
        )

    @property
    def missed(self) -> tuple[Gap, ...]:
        """The gaps that stay even when the cursor is followed to the end."""
        return tuple(gap for gap in self.gaps if not gap.resumes)

    @model_validator(mode="after")
    def _honest(self) -> Self:
        if self.complete and (self.cursor is not None or self.gaps):
            raise ValueError("a complete page has no cursor and no gaps")
        if not self.complete and self.cursor is None and not self.gaps:
            raise ValueError("an incomplete page names a cursor or a gap")
        return self


def read_all[T: BaseModel](
    read: Callable[[str | None], Page[T]], *, limit: int | None = None
) -> list[T] | None:
    """Every item, or None when the source was not read to its end."""
    items: list[T] = []
    for page in pages(read, limit=limit):
        items += page.items
        if page.missed:
            return None
        if page.cursor is None:
            return items
    return None


def pages[T: BaseModel](
    read: Callable[[str | None], Page[T]], *, limit: int | None = None
) -> Iterator[Page[T]]:
    """Yield each response with its gaps and terminal status intact."""
    cursor = None
    count = 0
    while limit is None or count < limit:
        page = read(cursor)
        yield page
        count += 1
        cursor = page.cursor
        if cursor is None:
            return
