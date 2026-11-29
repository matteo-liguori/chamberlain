"""The compact open-card index for mail triage (T-7a)."""

from chamberlain.app.context import Context
from chamberlain.limits import (
    OPEN_CARD_GOAL_CHARS,
    OPEN_CARD_RECOGNISE_CHARS,
    OPEN_CARD_TITLE_CHARS,
)


def open_cards_index(ctx: Context) -> tuple[str, ...]:
    """Open cards most recently updated first, one `handle | title | goal | recognise` line each."""
    rows = ctx.db.execute(
        "SELECT handle, title, goal, recognise FROM cards WHERE state = 'open' "
        "ORDER BY updated_at DESC, handle"
    )
    return tuple(
        " | ".join(
            (
                row["handle"],
                _line(row["title"], OPEN_CARD_TITLE_CHARS),
                _line(row["goal"], OPEN_CARD_GOAL_CHARS),
                _line(row["recognise"], OPEN_CARD_RECOGNISE_CHARS),
            )
        )
        for row in rows
    )


def _line(text: str, limit: int) -> str:
    line = " ".join(text.split())
    return line if len(line) <= limit else line[: limit - 1] + "…"
