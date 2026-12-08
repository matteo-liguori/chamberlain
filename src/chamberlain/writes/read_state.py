"""The owner's read-state options (`read_state` in the profile).

Marking mail read reaches no one, so it needs no permission (D1): an option that is on is
enough for the harness to mark filed or reported mail read.
"""

import sqlite3

from chamberlain.domain.read_state import ReadStateConfig
from chamberlain.store.schema import READ_STATE_KEY, get_state

ACTOR = "system:read_state"


def options(db: sqlite3.Connection) -> ReadStateConfig:
    """The options mirrored at the last start; both off when nothing was mirrored."""
    raw = get_state(db, READ_STATE_KEY)
    if raw is None:
        return ReadStateConfig()
    try:
        return ReadStateConfig.model_validate_json(raw)
    except ValueError:
        return ReadStateConfig()
