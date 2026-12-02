"""Upkeep rotation: which open cards a scheduled pass should check.

Contract: docs/contracts/06-memory.md (Upkeep rotation). A card's clock is `cards.checked_at`
(the reset rule is in `repo.bump_card`). Each scheduled pass is offered the open cards checked
longest ago, enough that the passes of the target cycle together cover every open card.
"""

import math
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timedelta

from chamberlain.attention.tuning import ROTATION_DAYS, STALE_CHECK_DAYS
from chamberlain.domain.timefmt import parse, ts
from chamberlain.runs import repo as runs_repo
from chamberlain.runs.schedule import REHEARSAL_SCHEDULE
from chamberlain.schema.tools import CardUpkeep
from chamberlain.store.db import placeholders

CHECKED = "COALESCE(c.checked_at, c.updated_at)"
"""The card's check time; a row written without one counts from its last update."""
_MAIL_SINCE = (
    "(SELECT count(*) FROM card_links l JOIN refs r ON r.handle = l.ref AND r.kind = 'message' "
    f"WHERE l.card = c.handle AND l.created_at > {CHECKED})"
)


@dataclass(frozen=True)
class RotationCard:
    handle: str
    checked_at: str
    updated_at: str
    open_actions: int
    mail_since: int
    """Messages linked since the last check."""
    has_context: bool
    """Still holds notes from the old system (they are folded in first)."""


def passes_in_cycle(db: sqlite3.Connection) -> int:
    """Scheduled passes expected in `ROTATION_DAYS`, from the enabled, unpaused schedules (not
    the rehearsal one; at least 1): each runs on its weekdays, so it counts `weekdays / 7` a day."""
    per_week = sum(
        len(s.weekdays)
        for s in runs_repo.schedules(db)
        if s.enabled and not s.paused and s.name != REHEARSAL_SCHEDULE
    )
    return max(1, int(per_week * ROTATION_DAYS / 7))


def rotation_size(open_cards: int, passes: int) -> int:
    return math.ceil(open_cards / max(1, passes))


def open_count(db: sqlite3.Connection) -> int:
    return int(db.execute("SELECT count(*) FROM cards WHERE state = 'open'").fetchone()[0])


def pass_size(db: sqlite3.Connection) -> int:
    """How many cards the next scheduled pass is given (store only; the plan counts the same)."""
    return rotation_size(open_count(db), passes_in_cycle(db))


def _select(
    db: sqlite3.Connection, now: datetime, where: str, params: tuple[object, ...], limit: int
) -> list[RotationCard]:
    rows = db.execute(
        f"SELECT c.handle, {CHECKED} AS checked_at, c.updated_at, "
        "(SELECT count(*) FROM actions a WHERE a.card = c.handle AND a.state = 'open') "
        f"AS open_actions, {_MAIL_SINCE} AS mail_since, EXISTS ("
        "SELECT 1 FROM imported_context i JOIN artifacts a ON a.handle = i.artifact "
        "JOIN artifact_owners o ON o.artifact = a.handle AND o.owner_kind = 'card' "
        "AND o.owner = c.handle WHERE i.card = c.handle AND a.state = 'live' "
        f"AND a.expires_at > ?) AS has_context FROM cards c WHERE c.state = 'open'{where} "
        "ORDER BY checked_at, c.handle LIMIT ?",
        (ts(now), *params, limit),
    )
    return [
        RotationCard(
            r["handle"],
            r["checked_at"],
            r["updated_at"],
            int(r["open_actions"]),
            int(r["mail_since"]),
            bool(r["has_context"]),
        )
        for r in rows
    ]


def rotation_cards(db: sqlite3.Connection, now: datetime) -> list[RotationCard]:
    """The open cards checked longest ago, as many as one pass takes. Closed cards never count."""
    return _select(db, now, "", (), pass_size(db))


def cards_of(db: sqlite3.Connection, now: datetime, handles: list[str]) -> list[RotationCard]:
    """The named cards that are still open, oldest check first (a resumed pass's own set)."""
    if not handles:
        return []
    marks = placeholders(handles)
    return _select(db, now, f" AND c.handle IN ({marks})", tuple(handles), len(handles))


def card_upkeep(db: sqlite3.Connection, handle: str) -> CardUpkeep | None:
    """How fresh an open card is and what mail came since, for the agent's decision."""
    row = db.execute(
        f"SELECT {CHECKED} AS checked_at, c.updated_at, {_MAIL_SINCE} AS mail_since "
        "FROM cards c WHERE c.handle = ? AND c.state = 'open'",
        (handle,),
    ).fetchone()
    if row is None:
        return None
    return CardUpkeep(
        checked_at=parse(row["checked_at"]),
        changed_at=parse(row["updated_at"]),
        mail_since_check=int(row["mail_since"]),
    )


def stale_cards(db: sqlite3.Connection, now: datetime) -> tuple[int, str | None]:
    """Open cards not checked for `STALE_CHECK_DAYS` or more, and the oldest check time."""
    edge = ts(now - timedelta(days=STALE_CHECK_DAYS))
    row = db.execute(
        f"SELECT count(*) FILTER (WHERE {CHECKED} <= ?) AS stale, min({CHECKED}) AS oldest "
        "FROM cards c WHERE c.state = 'open'",
        (edge,),
    ).fetchone()
    return int(row["stale"]), row["oldest"]
