"""The compact open-card index for mail triage (T-7a)."""

from chamberlain.app.context import Context
from chamberlain.limits import CARD_RECOGNISE_MAX, CARD_TITLE_MAX, OPEN_CARD_GOAL_CHARS
from chamberlain.schema.tools import CardLine


def open_cards_index(ctx: Context) -> tuple[CardLine, ...]:
    """Open cards most recently updated first, ready for the reply's character budget."""
    rows = ctx.db.execute(
        "SELECT handle, title, goal, recognise FROM cards WHERE state = 'open' "
        "ORDER BY updated_at DESC, handle"
    )
    return tuple(
        CardLine(
            handle=row["handle"],
            title=_line(row["title"], CARD_TITLE_MAX),
            goal=_line(row["goal"], OPEN_CARD_GOAL_CHARS),
            recognise=_line(row["recognise"], CARD_RECOGNISE_MAX),
        )
        for row in rows
    )


def _line(text: str, limit: int) -> str:
    line = " ".join(text.split())
    return line if len(line) <= limit else line[: limit - 1] + "…"
