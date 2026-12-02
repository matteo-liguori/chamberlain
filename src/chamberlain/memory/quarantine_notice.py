"""Telling the agent, once, what the sweeper moved to quarantine (M-26).

The notice rides on the agent's next Chamberlain reply (`attention.hooks.decorate`). It is a
harness notice, not an inbox event, so it is shown on any reply of an active session and marked
told only once a reply has actually carried it. Its wording lives here and nowhere else.
"""

import sqlite3
from dataclasses import dataclass
from pathlib import Path

from chamberlain.domain.events import EventKind
from chamberlain.memory import layout, repo
from chamberlain.ports.clock import Clock
from chamberlain.schema.envelope import Notice
from chamberlain.store.schema import get_state, set_state

TOLD_KEY = "memory.quarantine_told_through"
"""The `found_at` of the newest quarantined item the agent has been told about."""
LIST_MAX = 10
NAME_MAX = 100

SUMMARY = "Chamberlain moved files that are not allowed in the data folder to quarantine."
DETAIL = (
    "Chamberlain moved files that are not allowed in the data folder to quarantine: {items}. "
    "They will be deleted on {date}. If any must be kept, save the content the harness way "
    "(e.g. `keep` an artifact or fact on the right card, or the report) instead of loose files. "
    "If there is no proper place but it still needs keeping, raise it with the owner in the next "
    "report so they can decide; do not recreate loose files."
)


@dataclass(frozen=True)
class Untold:
    notice: Notice
    through: str
    """The newest `found_at` it covers; recorded once a reply carried the notice."""


def untold(db: sqlite3.Connection, data_root: Path) -> Untold | None:
    """The notice for held items the agent has not been told about, or None."""
    rows = repo.held_quarantine_found_after(db, get_state(db, TOLD_KEY) or "")
    if not rows:
        return None
    names = [_short(layout.relative_name(data_root, str(r["original_path"]))) for r in rows]
    items = ", ".join(names[:LIST_MAX])
    if len(names) > LIST_MAX:
        items += f" and {len(names) - LIST_MAX} more"
    date = min(str(r["delete_after"]) for r in rows)[:10]
    detail = DETAIL.format(items=items, date=date)
    return Untold(
        Notice(kind=EventKind.STORAGE_ORPHANS, summary=SUMMARY, detail=detail),
        through=max(str(r["found_at"]) for r in rows),
    )


def mark_told(db: sqlite3.Connection, clock: Clock, told: Untold) -> None:
    """Record that a reply carried the notice. Call inside the caller's transaction."""
    set_state(db, clock, TOLD_KEY, told.through)


def _short(name: str) -> str:
    return name if len(name) <= NAME_MAX else "..." + name[-(NAME_MAX - 3) :]
