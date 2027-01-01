"""All SQL of the memory track (S-4). Nothing else in the track writes a statement.

Tables written here: cards, actions,
card_links, notes, evidence, evidence_refs, artifacts, artifact_owners, refs,
leases, cursors, quarantine, facts. Tables of other tracks are only read (S-3).
Callers wrap writes in `store.db.transaction`; timestamps arrive as D-7 strings.
"""

import sqlite3
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass

from chamberlain.domain.operations import TERMINAL_STATES
from chamberlain.limits import TOTAL_ARTIFACT_BYTES
from chamberlain.ports.clock import Clock
from chamberlain.store.db import (
    chunked,
    exists,
    fetch_all,
    fetch_one,
    fetch_text,
    insert,
    insert_if_absent,
    placeholders,
    scalar,
    upsert,
)
from chamberlain.store.schema import OVER_BUDGET_KEY, get_state, set_state

Row = sqlite3.Row

# Reference locators looked up per query: more than the default chunk, they are short strings.
REF_CHUNK = 500

# --- liveness of owners, read from the owning tracks' tables (M-4, M-5) -------

LIVE_ACTION = "SELECT handle FROM actions WHERE state = 'open'"
_SETTLED = "(" + ", ".join(f"'{state}'" for state in sorted(TERMINAL_STATES)) + ")"
LIVE_OPERATION = (
    f"SELECT handle FROM operations WHERE state NOT IN {_SETTLED} "
    "OR COALESCE(settled_at, updated_at) > :grace_edge"
)
LIVE_GRANT = "SELECT handle FROM grants WHERE state IN ('proposed', 'active')"
OPEN_SESSIONS_SEEN = "SELECT handle FROM sessions WHERE ended_at IS NULL AND last_seen_at"
"""Sessions not ended, for a comparison with when each was last seen."""
LIVE_SESSION = f"{OPEN_SESSIONS_SEEN} > :idle_edge"

LIVE_RUN = "SELECT handle FROM runs"
LIVE_CARD = "SELECT handle FROM cards WHERE state = 'open'"


@dataclass(frozen=True)
class _Owner:
    table: str
    live: str
    """SELECT of the handles that are live owners."""


_OWNERS = {
    "action": _Owner("actions", LIVE_ACTION),
    "operation": _Owner("operations", LIVE_OPERATION),
    "grant": _Owner("grants", LIVE_GRANT),
    "session": _Owner("sessions", LIVE_SESSION),
    "run": _Owner("runs", LIVE_RUN),
    "card": _Owner("cards", LIVE_CARD),
}
_LIVE_BY_KIND = {kind: owner.live for kind, owner in _OWNERS.items()}
_EVIDENCE_LIVE = {kind: _LIVE_BY_KIND[kind] for kind in ("card", "action")} | {
    kind: f"SELECT handle FROM {_OWNERS[kind].table}" for kind in ("grant", "operation")
}
"""Evidence outlives a grant or operation until compaction, not until it ends (M-15)."""


@dataclass(frozen=True)
class Edges:
    """The two instants liveness is measured against."""

    grace_edge: str
    """Terminal operations settled after this are still live (M-4)."""
    idle_edge: str
    """Sessions last seen before this are idle (4 hours)."""


def owner_is_live(db: sqlite3.Connection, kind: str, handle: str, edges: Edges) -> bool:
    """Whether `handle` is a live owner of `kind` (action, operation, grant, session)."""
    sql = _LIVE_BY_KIND.get(kind)
    if sql is None:
        return False
    params = {"handle": handle, "grace_edge": edges.grace_edge, "idle_edge": edges.idle_edge}
    return exists(db, f"SELECT 1 FROM ({sql}) WHERE handle = :handle", params)


def owner_exists(db: sqlite3.Connection, kind: str, handle: str) -> bool:
    return get(db, _OWNERS[kind].table, handle) is not None


def opt[T](row: Row, column: str, convert: Callable[[str], T] = str) -> T | None:
    """`convert(str(row[column]))`, or None when the column is NULL."""
    return None if row[column] is None else convert(str(row[column]))


_KEY = {
    **dict.fromkeys(
        (
            *(owner.table for owner in _OWNERS.values()),
            "notes",
            "evidence",
            "artifacts",
            "refs",
            "events",
        ),
        "handle",
    ),
    "complex_cards": "card",
    "cursors": "id",
}
"""The tables `get` may read, with the column that names a row. Never built from a caller."""


def get(db: sqlite3.Connection, table: str, handle: str) -> Row | None:
    """One row of a whitelisted table by its key column; an unlisted table is a `KeyError`."""
    return fetch_one(db, f"SELECT * FROM {table} WHERE {_KEY[table]} = ?", (handle,))


def open_card_handles(db: sqlite3.Connection) -> list[str]:
    return [str(row["handle"]) for row in db.execute(LIVE_CARD)]


def get_card(db: sqlite3.Connection, handle: str) -> Row | None:
    return get(db, "cards", handle)


def get_action(db: sqlite3.Connection, handle: str) -> Row | None:
    return get(db, "actions", handle)


def get_evidence(db: sqlite3.Connection, handle: str) -> Row | None:
    return get(db, "evidence", handle)


_NEWEST = "created_at DESC, handle"
_SEARCH = {
    "cards": (
        ("title", "goal", "recognise", "position"),
        "",
        "state = 'open' DESC, updated_at DESC, handle",
    ),
    "artifacts": (
        ("reason", "COALESCE(filename, '')"),
        "state = 'live' AND ",
        _NEWEST,
    ),
    "evidence": (("text",), "", _NEWEST),
    "notes": (("text",), "", _NEWEST),
    "grants": (("title",), "", "proposed_at DESC, handle"),
    "operations": (("kind",), "", _NEWEST),
}
"""Per searchable table: the columns the text matches, a fixed condition, and the order."""


def search(
    db: sqlite3.Connection,
    table: str,
    text: str | None,
    limit: int,
    *,
    card_state: str | None = None,
) -> list[Row]:
    """Rows of a whitelisted table whose listed columns contain `text` (LIKE, escaped)."""
    columns, where, order = _SEARCH[table]
    like = " OR ".join(f"{column} LIKE ? ESCAPE '\\'" for column in columns)
    pattern = f"%{_like(text)}%" if text else "%"
    params = () if card_state is None else (card_state,)
    if card_state is not None:
        assert table == "cards"
        where += "state = ? AND "
    sql = f"SELECT * FROM {table} WHERE {where}({like}) ORDER BY {order} LIMIT ?"
    return fetch_all(db, sql, (*params, *[pattern] * len(columns), limit))


_DELETABLE = {
    ("complex_cards", "card"),
    ("card_links", "card"),
    ("notes", "handle"),
    ("notes", "action"),
    ("leases", "id"),
    ("refs", "handle"),
}
_HOLD_ITEM = {"evidence_refs": "evidence", "artifact_owners": "artifact"}


def delete(db: sqlite3.Connection, table: str, column: str, value: str) -> int:
    """Delete the rows of a whitelisted (table, column) that equal `value`."""
    if (table, column) not in _DELETABLE:
        raise KeyError((table, column))
    return db.execute(f"DELETE FROM {table} WHERE {column} = ?", (value,)).rowcount


def release_hold(db: sqlite3.Connection, table: str, item: str, owner: str | None) -> int:
    """Drop one owner's hold on an evidence or artifact row, or every hold when `owner` is None."""
    sql = f"DELETE FROM {table} WHERE {_HOLD_ITEM[table]} = ?"
    if owner is None:
        return db.execute(sql, (item,)).rowcount
    return db.execute(sql + " AND owner = ?", (item, owner)).rowcount


def release_all_of(db: sqlite3.Connection, table: str, owners: Sequence[str]) -> int:
    """Drop every hold these owners have in `evidence_refs` or `artifact_owners`."""
    if table not in _HOLD_ITEM:
        raise KeyError(table)
    return sum(
        db.execute(f"DELETE FROM {table} WHERE owner = ?", (owner,)).rowcount for owner in owners
    )


# --- cards -----------------------------------------------------------------


def open_card_hints(db: sqlite3.Connection) -> list[tuple[str, str]]:
    """Card handles and nonempty recognition hints for open cards."""
    rows = fetch_all(
        db, "SELECT handle, recognise FROM cards WHERE state = 'open' AND recognise != ''"
    )
    return [(row["handle"], row["recognise"]) for row in rows]


def insert_card(
    db: sqlite3.Connection,
    *,
    handle: str,
    title: str,
    goal: str,
    position: str,
    rules: str,
    over_cap: bool,
    review_at: str | None,
    now: str,
    recognise: str = "",
) -> None:
    insert(
        db,
        "cards",
        {
            "handle": handle,
            "title": title,
            "goal": goal,
            "position": position,
            "rules": rules,
            "recognise": recognise,
            "over_cap": over_cap,
            "review_at": review_at,
            "created_at": now,
            "updated_at": now,
            "checked_at": now,
        },
    )


def update_card(
    db: sqlite3.Connection,
    *,
    handle: str,
    title: str,
    goal: str,
    position: str,
    rules: str,
    over_cap: bool,
    review_at: str | None,
    now: str,
    recognise: str | None = None,
) -> None:
    db.execute(
        "UPDATE cards SET title = ?, goal = ?, position = ?, rules = ?, "
        "recognise = COALESCE(?, recognise), over_cap = ?, review_at = ?, "
        "version = version + 1, updated_at = ?, checked_at = ? WHERE handle = ?",
        (title, goal, position, rules, recognise, int(over_cap), review_at, now, now, handle),
    )


# The reset rule: a card's `checked_at` moves to now
# when the card is written (create, update, an action added, changed, finished or moved, reopen,
# close) and when the agent records a keep decision. Opening a card and linking or unlinking mail
# only bump the version: they are not a review. This is the one place that rule lives.


def bump_card(db: sqlite3.Connection, handle: str, now: str) -> None:
    """A write to the card's content or actions: version, update time and check time move."""
    db.execute(
        "UPDATE cards SET version = version + 1, updated_at = ?, checked_at = ? WHERE handle = ?",
        (now, now, handle),
    )


def bump_card_links(db: sqlite3.Connection, handle: str, now: str) -> None:
    """A link or unlink: the card changed but nobody has looked at it, so it stays unchecked."""
    db.execute(
        "UPDATE cards SET version = version + 1, updated_at = ? WHERE handle = ?", (now, handle)
    )


def mark_card_checked(db: sqlite3.Connection, handle: str, now: str) -> bool:
    """Record that an open card was looked at and kept as it is. Version and content stay."""
    changed = db.execute(
        "UPDATE cards SET checked_at = ? WHERE handle = ? AND state = 'open'", (now, handle)
    ).rowcount
    return changed > 0


def seed_card_recognise(
    db: sqlite3.Connection, handle: str, recognise: str, now: str, *, over_cap: bool
) -> bool:
    """Fill an open card's empty hint and flag it for review if newly over cap."""
    changed = db.execute(
        "UPDATE cards SET recognise = ?, version = version + 1, updated_at = ?, "
        "review_at = CASE WHEN ? AND NOT over_cap THEN ? ELSE review_at END, "
        "over_cap = MAX(over_cap, ?) WHERE handle = ? AND state = 'open' AND recognise = ''",
        (recognise, now, int(over_cap), now, int(over_cap), handle),
    ).rowcount
    return changed > 0


def close_card(db: sqlite3.Connection, handle: str, outcome: str, now: str, purge_at: str) -> None:
    """Compact to the outcome line and erase working fields (lifetime table)."""
    db.execute(
        "UPDATE cards SET state = 'closed', goal = '', position = '', rules = '', over_cap = 0, "
        "recognise = '', review_at = NULL, outcome = ?, closed_at = ?, purge_at = ?, "
        "version = version + 1, updated_at = ?, checked_at = ? WHERE handle = ?",
        (outcome, now, purge_at, now, now, handle),
    )


def reopen_card(db: sqlite3.Connection, handle: str, now: str) -> None:
    db.execute(
        "UPDATE cards SET state = 'open', outcome = NULL, closed_at = NULL, purge_at = NULL, "
        "version = version + 1, updated_at = ?, checked_at = ? WHERE handle = ?",
        (now, now, handle),
    )


def set_card_review(db: sqlite3.Connection, handle: str, review_at: str, over_cap: bool) -> None:
    """Make a card due for review now (or flag it over cap) without changing its content."""
    db.execute(
        "UPDATE cards SET review_at = ?, over_cap = ? WHERE handle = ? AND state = 'open'",
        (review_at, int(over_cap), handle),
    )


# --- what a repeat import has already carried (M-41) ------------------------------


def imported_item_done(db: sqlite3.Connection, kind: str, old_id: str) -> bool:
    return exists(db, "SELECT 1 FROM imported_items WHERE kind = ? AND old_id = ?", (kind, old_id))


def record_imported_item(
    db: sqlite3.Connection, kind: str, old_id: str, target: str, now: str
) -> None:
    insert(
        db,
        "imported_items",
        {
            "kind": kind,
            "old_id": old_id,
            "target": target,
            "imported_at": now,
        },
        or_ignore=True,
    )


# --- context carried over from the old harness (M-35) ----------------------------


def imported_context_done(db: sqlite3.Connection, case_id: str) -> bool:
    return exists(db, "SELECT 1 FROM imported_context WHERE case_id = ?", (case_id,))


def record_imported_context(
    db: sqlite3.Connection, case_id: str, card: str, artifact: str, now: str
) -> None:
    insert(
        db,
        "imported_context",
        {
            "case_id": case_id,
            "card": card,
            "artifact": artifact,
            "imported_at": now,
        },
        or_ignore=True,
    )


_LINKED_REFS = "card_links l JOIN refs r ON r.handle = l.ref"
MESSAGE_LINKS = f"{_LINKED_REFS} AND r.kind = 'message'"
"""Cards' links that are messages, with each message's reference."""
OWNED_ARTIFACTS = "artifacts a JOIN artifact_owners o ON o.artifact = a.handle"
"""Stored items with their holds."""
LIVE_HELD = (
    f"SELECT a.handle, a.created_at FROM {OWNED_ARTIFACTS} "
    "WHERE o.owner_kind = ? AND o.owner = ? AND a.state = 'live'"
)
"""The live items one owner holds; a caller adds its own conditions and order."""
SEEN_WITH_CARD = "mail_seen s LEFT JOIN cards c ON c.handle = s.suggested_card AND c.state = 'open'"
"""Attention's seen mail, each row with the open card suggested for it."""


def card_context_artifact(db: sqlite3.Connection, card: str, now: str) -> str | None:
    """The live, unexpired imported-context item a card holds, if any."""
    return fetch_text(
        db,
        f"{LIVE_HELD} AND a.expires_at > ? "
        "AND a.handle IN (SELECT artifact FROM imported_context) "
        "ORDER BY a.created_at DESC, a.handle LIMIT 1",
        ("card", card, now),
    )


# --- larger limits for complex cards (M-36) -------------------------------------------


_COMPLEX_OPEN = "complex_cards x JOIN cards c ON c.handle = x.card WHERE c.state = 'open'"


def complex_rows(db: sqlite3.Connection, state: str) -> list[Row]:
    return fetch_all(
        db,
        f"SELECT x.*, c.title AS title FROM {_COMPLEX_OPEN} "
        "AND x.state = ? ORDER BY x.requested_at, x.card",
        (state,),
    )


def complex_decisions(db: sqlite3.Connection, since: str) -> list[Row]:
    """Answers the owner gave to a larger-limit request since `since`, for open cards."""
    return fetch_all(
        db,
        f"SELECT x.card, x.state, x.decided_at, x.blocked_until FROM {_COMPLEX_OPEN} "
        "AND x.state IN ('approved', 'declined') AND x.decided_at >= ? ORDER BY x.card",
        (since,),
    )


def set_complex(
    db: sqlite3.Connection,
    *,
    card: str,
    state: str,
    reason: str,
    requested_at: str,
    decided_at: str | None,
    blocked_until: str | None,
) -> None:
    upsert(
        db,
        "complex_cards",
        {
            "card": card,
            "state": state,
            "reason": reason,
            "requested_at": requested_at,
            "decided_at": decided_at,
            "blocked_until": blocked_until,
        },
        key=("card",),
    )


def cards_for_ref(db: sqlite3.Connection, ref: str) -> list[str]:
    rows = db.execute("SELECT card FROM card_links WHERE ref = ? ORDER BY created_at", (ref,))
    return [str(row["card"]) for row in rows]


def link_card(
    db: sqlite3.Connection,
    card: str,
    ref: str,
    internet_message_id: str | None,
    now: str,
    *,
    event_id: str | None = None,
) -> bool:
    cursor = insert_if_absent(
        db,
        "card_links",
        {
            "card": card,
            "ref": ref,
            "internet_message_id": internet_message_id,
            "created_at": now,
            "event_id": event_id,
        },
        key=("card", "ref"),
    )
    return cursor.rowcount == 1


def unlink_card(db: sqlite3.Connection, card: str, ref: str) -> bool:
    return (
        db.execute("DELETE FROM card_links WHERE card = ? AND ref = ?", (card, ref)).rowcount == 1
    )


def card_links_page(
    db: sqlite3.Connection, card: str, offset: int, limit: int
) -> tuple[list[Row], int]:
    total = scalar(db, "SELECT COUNT(*) FROM card_links WHERE card = ?", (card,))
    if offset >= total:
        return [], total
    rows = fetch_all(
        db,
        f"SELECT r.handle, r.kind FROM {_LINKED_REFS} "
        "WHERE l.card = ? ORDER BY l.created_at DESC, l.ref LIMIT ? OFFSET ?",
        (card, limit, offset),
    )
    return rows, total


def linked_message_refs(db: sqlite3.Connection) -> list[tuple[str, str, str]]:
    """(card, source, locator) of messages linked to open cards, newest links first."""
    rows = db.execute(
        "SELECT l.card AS card, r.source_id AS source_id, r.locator AS locator "
        f"FROM {MESSAGE_LINKS} JOIN cards c ON c.handle = l.card AND c.state = 'open' "
        "ORDER BY l.created_at DESC"
    )
    return [(r["card"], r["source_id"], r["locator"]) for r in rows]


def purge_closed_cards(db: sqlite3.Connection, now: str) -> int:
    return db.execute(
        "DELETE FROM cards WHERE state = 'closed' AND purge_at IS NOT NULL AND purge_at <= ?",
        (now,),
    ).rowcount


# --- actions and notes -------------------------------------------------------


def insert_action(
    db: sqlite3.Connection,
    *,
    handle: str,
    card: str,
    title: str,
    due_at: str | None,
    snooze_until: str | None,
    now: str,
    important: bool = False,
    for_owner: bool = False,
    ask: str = "question",
    permission_grant: str | None = None,
    owner_ask_run: str | None = None,
) -> None:
    insert(
        db,
        "actions",
        {
            "handle": handle,
            "card": card,
            "title": title,
            "due_at": due_at,
            "snooze_until": snooze_until,
            "important": important,
            "for_owner": for_owner,
            "ask": ask,
            "created_at": now,
            "updated_at": now,
            "permission_grant": permission_grant,
            "owner_ask_run": owner_ask_run if for_owner else None,
        },
    )


ACTIONS_WITH_CARD = "actions a JOIN cards c ON c.handle = a.card"
NOT_SNOOZED_ASK = (
    "c.state = 'open' AND a.important = 0 AND (a.snooze_until IS NULL OR a.snooze_until <= ?)"
)
"""An action of an open card that is neither an important date nor snoozed past `?`."""


def open_permission_actions(db: sqlite3.Connection) -> list[Row]:
    return fetch_all(
        db,
        f"SELECT a.* FROM {ACTIONS_WITH_CARD} "
        "WHERE a.state = 'open' AND c.state = 'open' AND a.permission_grant IS NOT NULL "
        "ORDER BY a.created_at, a.handle",
        (),
    )


def action_for_permission(db: sqlite3.Connection, grant: str) -> Row | None:
    return fetch_one(
        db, "SELECT * FROM actions WHERE state = 'open' AND permission_grant = ?", (grant,)
    )


def open_actions(db: sqlite3.Connection, card: str) -> list[Row]:
    return fetch_all(
        db,
        "SELECT * FROM actions WHERE card = ? AND state = 'open' ORDER BY created_at, handle",
        (card,),
    )


def action_handles(db: sqlite3.Connection, card: str, open_only: bool) -> list[str]:
    sql = "SELECT handle FROM actions WHERE card = ?"
    if open_only:
        sql += " AND state = 'open'"
    return [str(row["handle"]) for row in db.execute(sql, (card,))]


def update_action(
    db: sqlite3.Connection,
    *,
    handle: str,
    title: str,
    due_at: str | None,
    snooze_until: str | None,
    now: str,
    important: bool | None = None,
    for_owner: bool | None = None,
    ask: str | None = None,
    owner_ask_run: str | None = None,
) -> None:
    waiting = None if for_owner is None else int(for_owner)
    db.execute(
        "UPDATE actions SET title = ?, due_at = ?, snooze_until = ?, "
        "important = coalesce(?, important), for_owner = coalesce(?, for_owner), "
        "ask = coalesce(?, ask), "
        "owner_ask_run = CASE WHEN ? = 0 THEN NULL WHEN ? = 1 AND for_owner = 0 THEN ? "
        "ELSE owner_ask_run END, "
        "updated_at = ? WHERE handle = ?",
        (
            title,
            due_at,
            snooze_until,
            None if important is None else int(important),
            waiting,
            ask,
            waiting,
            waiting,
            owner_ask_run,
            now,
            handle,
        ),
    )


def move_action(db: sqlite3.Connection, handle: str, card: str, now: str) -> None:
    db.execute("UPDATE actions SET card = ?, updated_at = ? WHERE handle = ?", (card, now, handle))


def live_grant_for_action(db: sqlite3.Connection, action: str) -> str | None:
    """A proposed or active grant (a held draft) that names this action."""
    return fetch_text(
        db,
        f"{LIVE_GRANT} AND action = ? LIMIT 1",
        (action,),
    )


def end_action(
    db: sqlite3.Connection, handle: str, state: str, outcome: str, now: str, purge_at: str
) -> None:
    """Finish or drop: state, outcome line and purge date (lifetime table)."""
    db.execute(
        "UPDATE actions SET state = ?, outcome = ?, closed_at = ?, purge_at = ?, "
        "due_at = NULL, snooze_until = NULL, updated_at = ? WHERE handle = ?",
        (state, outcome, now, purge_at, now, handle),
    )


def purge_ended_actions(db: sqlite3.Connection, now: str) -> int:
    return db.execute(
        "DELETE FROM actions WHERE state != 'open' AND purge_at IS NOT NULL AND purge_at <= ?",
        (now,),
    ).rowcount


def insert_note(db: sqlite3.Connection, handle: str, action: str, text: str, now: str) -> None:
    insert(
        db,
        "notes",
        {
            "handle": handle,
            "action": action,
            "text": text,
            "created_at": now,
            "updated_at": now,
        },
    )


def notes_of(db: sqlite3.Connection, action: str) -> list[Row]:
    return fetch_all(
        db, "SELECT * FROM notes WHERE action = ? ORDER BY created_at, handle", (action,)
    )


def delete_idle_notes(db: sqlite3.Connection, idle_edge: str) -> int:
    """Hard cap: a note untouched for 30 days goes even if its action is open."""
    return db.execute("DELETE FROM notes WHERE updated_at <= ?", (idle_edge,)).rowcount


def delete_notes_of_ended_actions(db: sqlite3.Connection) -> int:
    return db.execute(
        "DELETE FROM notes WHERE action IN (SELECT handle FROM actions WHERE state != 'open')"
    ).rowcount


def mail_tracking(db: sqlite3.Connection, source: str, keys: list[str]) -> dict[str, sqlite3.Row]:
    """Read the known disposition and possible suggestion for each message identity."""
    found: dict[str, sqlite3.Row] = {}
    for chunk in chunked(keys):
        marks = placeholders(chunk)
        rows = db.execute(
            "SELECT s.message_key AS message, s.disposition, s.triaged, "
            f"c.handle AS card, c.title AS title FROM {SEEN_WITH_CARD} "
            f"WHERE s.source_id = ? AND s.message_key IN ({marks})",
            (source, *chunk),
        )
        found.update((str(row["message"]), row) for row in rows)
    return found


# --- evidence ----------------------------------------------------------------


def insert_evidence(
    db: sqlite3.Connection,
    *,
    handle: str,
    text: str,
    ref: str | None,
    subject_sha256: str | None,
    session: str | None,
    now: str,
) -> None:
    insert(
        db,
        "evidence",
        {
            "handle": handle,
            "text": text,
            "ref": ref,
            "subject_sha256": subject_sha256,
            "session": session,
            "created_at": now,
        },
    )


def add_evidence_ref(
    db: sqlite3.Connection, evidence: str, owner_kind: str, owner: str, now: str
) -> None:
    insert(
        db,
        "evidence_refs",
        {
            "evidence": evidence,
            "owner_kind": owner_kind,
            "owner": owner,
            "created_at": now,
        },
        or_ignore=True,
    )


def evidence_referrers(db: sqlite3.Connection, evidence: str) -> int:
    return scalar(db, "SELECT count(*) FROM evidence_refs WHERE evidence = ?", (evidence,))


def delete_unreferenced_evidence(db: sqlite3.Connection) -> int:
    return db.execute(
        "DELETE FROM evidence WHERE handle NOT IN (SELECT evidence FROM evidence_refs)"
    ).rowcount


def delete_dead_evidence_refs(db: sqlite3.Connection) -> int:
    """Referrers that are gone no longer hold evidence (M-15)."""
    return db.execute(
        f"DELETE FROM evidence_refs WHERE NOT ({_live_owner('', _EVIDENCE_LIVE)})"
    ).rowcount


# --- artifacts and owners ------------------------------------------------------


def insert_artifact(
    db: sqlite3.Connection,
    *,
    handle: str,
    kind: str,
    media_type: str,
    size: int,
    sha256: str,
    filename: str | None,
    reason: str,
    now: str,
    expires_at: str,
) -> None:
    insert(
        db,
        "artifacts",
        {
            "handle": handle,
            "kind": kind,
            "media_type": media_type,
            "size": size,
            "sha256": sha256,
            "filename": filename,
            "reason": reason,
            "created_at": now,
            "expires_at": expires_at,
        },
    )


def add_artifact_owner(
    db: sqlite3.Connection, artifact: str, owner_kind: str, owner: str, now: str
) -> None:
    insert(
        db,
        "artifact_owners",
        {
            "artifact": artifact,
            "owner_kind": owner_kind,
            "owner": owner,
            "created_at": now,
        },
        or_ignore=True,
    )


def artifact_owners(db: sqlite3.Connection, artifact: str) -> list[Row]:
    return fetch_all(
        db,
        "SELECT * FROM artifact_owners WHERE artifact = ? ORDER BY created_at, owner",
        (artifact,),
    )


def action_artifacts(db: sqlite3.Connection, action: str, now: str) -> list[str]:
    rows = fetch_all(
        db,
        f"{LIVE_HELD} AND a.expires_at > ?",
        ("action", action, now),
    )
    return [str(row["handle"]) for row in rows]


def remove_holds_of(db: sqlite3.Connection, owners: Sequence[str]) -> list[str]:
    """Drop every hold these owners have; return the artifacts that lost one."""
    touched = [
        str(row["artifact"])
        for owner in owners
        for row in db.execute("SELECT artifact FROM artifact_owners WHERE owner = ?", (owner,))
    ]
    release_all_of(db, "artifact_owners", owners)
    return touched


def drop_artifact_hold(db: sqlite3.Connection, artifact: str, owner: str | None) -> None:
    """Drop one owner's hold, or every hold; an artifact left with none is released."""
    release_hold(db, "artifact_owners", artifact, owner)
    release_if_unheld(db, artifact)


def release_if_unheld(db: sqlite3.Connection, artifact: str) -> bool:
    """A live artifact with no holds left becomes `released` (M-10)."""
    if exists(db, "SELECT 1 FROM artifact_owners WHERE artifact = ?", (artifact,)):
        return False
    return (
        db.execute(
            "UPDATE artifacts SET state = 'released' WHERE handle = ? AND state = 'live'",
            (artifact,),
        ).rowcount
        > 0
    )


def _live_owner(prefix: str = "", live: dict[str, str] = _LIVE_BY_KIND) -> str:
    """SQL true where the row's (owner_kind, owner) is a live owner, per `live` (kind to SELECT)."""
    return " OR ".join(
        f"({prefix}owner_kind = '{kind}' AND {prefix}owner IN ({sql}))"
        for kind, sql in live.items()
    )


def _edge_params(edges: Edges) -> dict[str, str]:
    return {"grace_edge": edges.grace_edge, "idle_edge": edges.idle_edge}


def dead_holds(db: sqlite3.Connection, edges: Edges) -> list[Row]:
    """Holds whose owner is no longer live (M-4)."""
    sql = f"SELECT artifact, owner FROM artifact_owners WHERE NOT ({_live_owner()})"
    return fetch_all(db, sql, _edge_params(edges))


def count_artifacts_without_live_owner(db: sqlite3.Connection, edges: Edges) -> int:
    """Live artifacts that no live owner holds (the `artifacts_without_owner` metric)."""
    row = db.execute(
        "SELECT count(*) FROM artifacts a WHERE a.state = 'live' AND NOT EXISTS ("
        "SELECT 1 FROM artifact_owners o WHERE o.artifact = a.handle "
        f"AND ({_live_owner('o.')}))",
        _edge_params(edges),
    ).fetchone()
    return int(row[0])


_EXPIRED_ARTIFACTS = (
    "SELECT handle FROM artifacts WHERE state = 'live' AND expires_at <= ? "
    "AND handle NOT IN (SELECT artifact FROM artifact_owners WHERE owner_kind = 'operation')"
)
"""Live artifacts past `expires_at` that no operation still holds (M-11)."""


def expirable_artifacts(db: sqlite3.Connection, now: str) -> list[str]:
    return [str(row["handle"]) for row in db.execute(_EXPIRED_ARTIFACTS, (now,))]


def artifact_expired(db: sqlite3.Connection, handle: str, now: str) -> bool:
    return exists(db, f"{_EXPIRED_ARTIFACTS} AND handle = ?", (now, handle))


def unheld_live_artifacts(db: sqlite3.Connection) -> list[str]:
    rows = db.execute(
        "SELECT handle FROM artifacts WHERE state = 'live' "
        "AND handle NOT IN (SELECT artifact FROM artifact_owners)"
    )
    return [str(row["handle"]) for row in rows]


def set_artifact_state(
    db: sqlite3.Connection, handle: str, state: str, deleted_at: str | None = None
) -> None:
    db.execute(
        "UPDATE artifacts SET state = ?, deleted_at = COALESCE(?, deleted_at) WHERE handle = ?",
        (state, deleted_at, handle),
    )


def renew_artifact(db: sqlite3.Connection, handle: str, expires_at: str) -> None:
    db.execute(
        "UPDATE artifacts SET expires_at = ? WHERE handle = ? AND state = 'live'",
        (expires_at, handle),
    )


def released_shas(db: sqlite3.Connection) -> list[str]:
    rows = db.execute("SELECT DISTINCT sha256 FROM artifacts WHERE state = 'released'")
    return [str(row["sha256"]) for row in rows]


def sha_has_live_row(db: sqlite3.Connection, sha256: str) -> bool:
    return exists(db, "SELECT 1 FROM artifacts WHERE sha256 = ? AND state = 'live'", (sha256,))


def mark_sha_deleted(db: sqlite3.Connection, sha256: str, now: str) -> int:
    return db.execute(
        "UPDATE artifacts SET state = 'deleted', deleted_at = ? "
        "WHERE sha256 = ? AND state = 'released'",
        (now, sha256),
    ).rowcount


def live_artifacts(db: sqlite3.Connection) -> list[Row]:
    return fetch_all(db, "SELECT * FROM artifacts WHERE state = 'live'")


def known_shas(db: sqlite3.Connection) -> set[str]:
    """Hashes with a row that is not yet a tombstone (live or released)."""
    rows = db.execute("SELECT DISTINCT sha256 FROM artifacts WHERE state != 'deleted'")
    return {str(row["sha256"]) for row in rows}


def purge_tombstones(db: sqlite3.Connection, edge: str) -> int:
    return db.execute(
        "DELETE FROM artifacts WHERE state = 'deleted' AND deleted_at IS NOT NULL "
        "AND deleted_at <= ?",
        (edge,),
    ).rowcount


def total_stored_bytes(db: sqlite3.Connection) -> int:
    """Bytes on disk: each hash counted once."""
    return scalar(
        db,
        "SELECT COALESCE(SUM(size), 0) FROM "
        "(SELECT DISTINCT sha256, size FROM artifacts WHERE state IN ('live', 'released'))",
    )


def card_live_bytes(db: sqlite3.Connection, card: str) -> int:
    return scalar(
        db,
        "SELECT COALESCE(SUM(a.size), 0) FROM artifacts a WHERE a.state = 'live' AND "
        "a.handle IN (SELECT o.artifact FROM artifact_owners o WHERE "
        "(o.owner_kind = 'action' AND o.owner IN (SELECT handle FROM actions WHERE card = ?)) "
        "OR (o.owner_kind = 'card' AND o.owner = ?))",
        (card, card),
    )


def card_of_action(db: sqlite3.Connection, action: str) -> str | None:
    return fetch_text(db, "SELECT card FROM actions WHERE handle = ?", (action,))


def cards_over_artifact_budget(db: sqlite3.Connection, limit: int) -> list[tuple[str, int]]:
    rows = db.execute(
        "SELECT card, SUM(size) AS n FROM ("
        f"SELECT ac.card AS card, a.size AS size FROM {OWNED_ARTIFACTS} "
        "AND o.owner_kind = 'action' "
        "JOIN actions ac ON ac.handle = o.owner WHERE a.state = 'live' "
        f"UNION ALL SELECT o.owner AS card, a.size AS size FROM {OWNED_ARTIFACTS} "
        "AND o.owner_kind = 'card' "
        "WHERE a.state = 'live') GROUP BY card HAVING SUM(size) > ?",
        (limit,),
    )
    return [(str(row["card"]), int(row["n"])) for row in rows]


def largest_live(db: sqlite3.Connection, limit: int) -> list[tuple[str, int]]:
    rows = db.execute(
        "SELECT handle, size FROM artifacts WHERE state = 'live' ORDER BY size DESC, handle "
        "LIMIT ?",
        (limit,),
    )
    return [(str(row["handle"]), int(row["size"])) for row in rows]


# --- refs ------------------------------------------------------------------------


def find_ref(db: sqlite3.Connection, source: str, kind: str, locator: str) -> Row | None:
    return fetch_one(
        db,
        "SELECT * FROM refs WHERE source_id = ? AND kind = ? AND locator = ?",
        (source, kind, locator),
    )


def ref_handles(
    db: sqlite3.Connection, source: str, kind: str, locators: list[str]
) -> dict[str, str]:
    handles: dict[str, str] = {}
    for group in chunked(locators, REF_CHUNK):
        marks = placeholders(group)
        rows = db.execute(
            "SELECT locator, handle FROM refs WHERE source_id = ? AND kind = ? "
            f"AND locator IN ({marks})",
            (source, kind, *group),
        )
        handles.update((row["locator"], row["handle"]) for row in rows)
    return handles


def refs_by_locator(db: sqlite3.Connection, locator: str, source: str | None) -> list[Row]:
    if source is None:
        return fetch_all(db, "SELECT * FROM refs WHERE locator = ?", (locator,))
    return fetch_all(
        db, "SELECT * FROM refs WHERE locator = ? AND source_id = ?", (locator, source)
    )


def insert_ref(
    db: sqlite3.Connection,
    *,
    handle: str,
    kind: str,
    source: str,
    locator: str,
    internet_message_id: str | None,
    now: str,
) -> None:
    insert(
        db,
        "refs",
        {
            "handle": handle,
            "kind": kind,
            "source_id": source,
            "locator": locator,
            "internet_message_id": internet_message_id,
            "first_seen_at": now,
            "last_seen_at": now,
        },
    )


def touch_ref(
    db: sqlite3.Connection, handle: str, internet_message_id: str | None, now: str
) -> None:
    db.execute(
        "UPDATE refs SET last_seen_at = ?, internet_message_id = COALESCE(?, internet_message_id) "
        "WHERE handle = ?",
        (now, internet_message_id, handle),
    )


def set_ref_locator(db: sqlite3.Connection, handle: str, locator: str, now: str) -> None:
    db.execute(
        "UPDATE refs SET locator = ?, last_seen_at = ? WHERE handle = ?", (locator, now, handle)
    )
    db.execute(
        "UPDATE card_links SET event_id = ? WHERE ref = ? AND event_id IS NOT NULL",
        (locator, handle),
    )


def rewrite_ref_users(db: sqlite3.Connection, old: str, new: str) -> None:
    """Point every record that named handle `old` at handle `new` (used by repoint)."""
    db.execute(
        "INSERT INTO card_links (card, ref, internet_message_id, created_at, event_id) "
        "SELECT card, ?, internet_message_id, created_at, event_id FROM card_links WHERE ref = ? "
        "ON CONFLICT(card, ref) DO UPDATE SET "
        "internet_message_id = COALESCE(NULLIF(card_links.internet_message_id, ''), "
        "excluded.internet_message_id), "
        "created_at = MIN(card_links.created_at, excluded.created_at)",
        (new, old),
    )
    db.execute("DELETE FROM card_links WHERE ref = ?", (old,))
    db.execute("UPDATE evidence SET ref = ? WHERE ref = ?", (new, old))


def delete_stale_refs(db: sqlite3.Connection, edge: str) -> int:
    """Refs unseen since `edge` and held by no live record (lifetime table)."""
    return db.execute(
        "DELETE FROM refs WHERE last_seen_at <= ? "
        "AND handle NOT IN (SELECT ref FROM card_links) "
        "AND handle NOT IN (SELECT ref FROM evidence WHERE ref IS NOT NULL) "
        "AND NOT EXISTS (SELECT 1 FROM operations o WHERE o.refs_json LIKE '%' || refs.handle "
        f"|| '%' AND o.state NOT IN {_SETTLED})",
        (edge,),
    ).rowcount


# --- cursors and leases --------------------------------------------------------------


def insert_cursor(
    db: sqlite3.Connection,
    *,
    cursor_id: str,
    session: str,
    tool: str,
    query_sha256: str,
    payload_json: str,
    now: str,
    expires_at: str,
) -> None:
    insert(
        db,
        "cursors",
        {
            "id": cursor_id,
            "session": session,
            "tool": tool,
            "query_sha256": query_sha256,
            "payload_json": payload_json,
            "created_at": now,
            "expires_at": expires_at,
        },
    )


def delete_expired_cursors(db: sqlite3.Connection, now: str, idle_edge: str) -> int:
    """Expired cursors, and those of sessions that ended or went idle."""
    return db.execute(
        f"DELETE FROM cursors WHERE expires_at <= :now OR session NOT IN ({LIVE_SESSION})",
        {"now": now, "idle_edge": idle_edge},
    ).rowcount


def insert_lease(
    db: sqlite3.Connection, *, lease_id: str, artifact: str, path: str, now: str, expires_at: str
) -> None:
    insert(
        db,
        "leases",
        {
            "id": lease_id,
            "artifact": artifact,
            "path": path,
            "created_at": now,
            "expires_at": expires_at,
        },
    )


def expired_leases(db: sqlite3.Connection, now: str) -> list[Row]:
    return fetch_all(db, "SELECT * FROM leases WHERE expires_at <= ? ORDER BY id", (now,))


def all_leases(db: sqlite3.Connection) -> list[Row]:
    return fetch_all(db, "SELECT * FROM leases")


# --- quarantine ---------------------------------------------------------------------------


def insert_quarantine(
    db: sqlite3.Connection,
    *,
    original: str,
    quarantined: str,
    size: int,
    found_at: str,
    delete_after: str,
) -> None:
    insert(
        db,
        "quarantine",
        {
            "original_path": original,
            "quarantined_path": quarantined,
            "size": size,
            "found_at": found_at,
            "delete_after": delete_after,
        },
    )


def due_quarantine(db: sqlite3.Connection, now: str) -> list[Row]:
    return fetch_all(
        db,
        "SELECT * FROM quarantine WHERE state = 'held' AND delete_after <= ? ORDER BY id",
        (now,),
    )


def mark_quarantine_deleted(db: sqlite3.Connection, row_id: int) -> None:
    db.execute("UPDATE quarantine SET state = 'deleted' WHERE id = ?", (row_id,))


def purge_quarantine_rows(db: sqlite3.Connection, edge: str) -> int:
    return db.execute(
        "DELETE FROM quarantine WHERE state = 'deleted' AND delete_after <= ?", (edge,)
    ).rowcount


def held_quarantine(db: sqlite3.Connection) -> list[Row]:
    return fetch_all(db, "SELECT * FROM quarantine WHERE state = 'held'")


def held_quarantine_found_after(db: sqlite3.Connection, after: str) -> list[Row]:
    """Held items found after `after`, oldest first: what the agent has not been told yet."""
    return fetch_all(
        db,
        "SELECT * FROM quarantine WHERE state = 'held' AND found_at > ? ORDER BY found_at, id",
        (after,),
    )


# --- reading other tracks' tables, for views and metrics ----------------------------------


def _like(text: str | None) -> str:
    if text is None:
        return ""
    return text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


# --- event labels (the category the agent gave a calendar event; migration 0130) -----------------


def upsert_event_label(
    db: sqlite3.Connection,
    *,
    identity: str,
    category: str,
    title: str,
    last_day: str,
    now: str,
) -> None:
    upsert(
        db,
        "event_labels",
        {
            "identity": identity,
            "category": category,
            "title": title,
            "last_day": last_day,
            "labelled_at": now,
        },
        key=("identity",),
    )


def event_labels_since(db: sqlite3.Connection, day: str) -> list[Row]:
    """Labels of events that end on or after `day` (a civil date)."""
    return fetch_all(
        db, "SELECT identity, category, title FROM event_labels WHERE last_day >= ?", (day,)
    )


def delete_event_labels_before(db: sqlite3.Connection, day: str) -> int:
    db.execute("DELETE FROM event_pairs WHERE last_day < ?", (day,))
    return db.execute("DELETE FROM event_labels WHERE last_day < ?", (day,)).rowcount


def upsert_event_pair(db: sqlite3.Connection, row: dict[str, str]) -> None:
    upsert(db, "event_pairs", row, key=("a", "b"))


def delete_event_pair(db: sqlite3.Connection, a: str, b: str) -> bool:
    return db.execute("DELETE FROM event_pairs WHERE a = ? AND b = ?", (a, b)).rowcount > 0


def event_pairs_since(
    db: sqlite3.Connection, day: str, kind: str | None = None
) -> set[tuple[str, str]]:
    """Decided pairs (a < b) of events ending on or after `day`, of one kind or all."""
    rows = db.execute(
        "SELECT a, b FROM event_pairs WHERE last_day >= ? AND (? IS NULL OR kind = ?)",
        (day, kind, kind),
    )
    return {(r["a"], r["b"]) for r in rows}


@dataclass(frozen=True)
class CardRow:
    handle: str
    title: str
    review_at: str | None
    over_cap: bool
    has_context: bool = False
    """The card still holds notes carried over from the old system (M-35)."""
    open_actions: int = 0
    goal: str = ""
    position: str = ""
    updated_at: str = ""


def card_rows(rows: Iterable[Row]) -> list[CardRow]:
    """Card rows, whose columns are named like `CardRow`'s fields, with the flags as booleans."""
    cards: list[CardRow] = []
    for row in rows:
        values = dict(row)
        for flag in ("over_cap", "has_context"):
            if flag in values:
                values[flag] = bool(values[flag])
        cards.append(CardRow(**values))
    return cards


@dataclass(frozen=True)
class OverBudget:
    """Storage over its budget: of one card, or of everything when `card` is None."""

    card: str | None
    used: int
    limit: int


def set_over_budget(db: sqlite3.Connection, clock: Clock, over: Iterable[OverBudget]) -> None:
    """Stored as "0", or "<card or total>:<used>/<limit>[,...]"."""
    text = ",".join(f"{item.card or 'total'}:{item.used}/{item.limit}" for item in over)
    set_state(db, clock, OVER_BUDGET_KEY, text or "0")


def over_budget(db: sqlite3.Connection) -> list[OverBudget]:
    """What the last sweep found over its budget."""
    value = get_state(db, OVER_BUDGET_KEY)
    if value in (None, "", "0"):
        return []
    found: list[OverBudget] = []
    for part in value.split(","):
        scope, _, figures = part.rpartition(":")
        used, _, limit = figures.partition("/")
        if used.isdigit() and limit.isdigit():
            card = scope if scope.startswith("card_") else None
            found.append(OverBudget(card, int(used), int(limit)))
    return found or [OverBudget(None, 0, TOTAL_ARTIFACT_BYTES)]


@dataclass(frozen=True)
class ActionLine:
    handle: str
    card: str
    card_title: str
    title: str
    due_at: str | None
    snooze_until: str | None
    for_owner: bool = False
    created_at: str = ""
    important: bool = False


def action_lines(
    db: sqlite3.Connection,
    where: str,
    params: tuple[str, ...],
    order: str = "a.due_at, a.handle",
    limit: int = -1,
) -> list[ActionLine]:
    """Open actions with their card's title; `where` and `order` are the caller's own SQL."""
    rows = db.execute(
        "SELECT a.handle, a.card, c.title AS card_title, a.title, a.due_at, a.snooze_until, "
        f"a.for_owner, a.created_at, a.important FROM {ACTIONS_WITH_CARD} "
        f"WHERE a.state = 'open' AND {where} "
        f"ORDER BY {order} LIMIT ?",
        (*params, limit),
    )
    return [
        ActionLine(r[0], r[1], r[2], r[3], r[4], r[5], bool(r[6]), str(r[7]), bool(r[8]))
        for r in rows
    ]


# --- lasting facts (migration 0440) ------------------------------------------------------------


def fact_by_key(db: sqlite3.Connection, subject: str, field: str) -> Row | None:
    """The fact for this subject and field, whatever the case of either (the table's own key)."""
    return fetch_one(
        db,
        "SELECT * FROM facts WHERE subject = ? COLLATE NOCASE AND field = ? COLLATE NOCASE",
        (subject, field),
    )


def count_facts(db: sqlite3.Connection) -> int:
    return scalar(db, "SELECT COUNT(*) FROM facts")


def insert_fact(
    db: sqlite3.Connection,
    *,
    handle: str,
    subject: str,
    field: str,
    value: str,
    now: str,
    by: str,
) -> None:
    insert(
        db,
        "facts",
        {
            "handle": handle,
            "subject": subject,
            "field": field,
            "value": value,
            "updated_at": now,
            "updated_by": by,
        },
    )


def update_fact(
    db: sqlite3.Connection,
    *,
    handle: str,
    subject: str,
    field: str,
    value: str,
    now: str,
    by: str,
) -> None:
    db.execute(
        "UPDATE facts SET subject = ?, field = ?, value = ?, updated_at = ?, updated_by = ? "
        "WHERE handle = ?",
        (subject, field, value, now, by, handle),
    )


def delete_fact(db: sqlite3.Connection, handle: str) -> int:
    return db.execute("DELETE FROM facts WHERE handle = ?", (handle,)).rowcount


def all_facts(db: sqlite3.Connection) -> list[Row]:
    """Every fact, grouped by subject and field (the cap keeps this small)."""
    return fetch_all(
        db, "SELECT * FROM facts ORDER BY subject COLLATE NOCASE, field COLLATE NOCASE, handle"
    )


def fact_subjects(db: sqlite3.Connection) -> list[tuple[str, str]]:
    """Each fact's handle and subject, newest update first (repeats are the caller's)."""
    rows = fetch_all(
        db, "SELECT handle, subject FROM facts ORDER BY updated_at DESC, subject, field"
    )
    return [(str(row["handle"]), str(row["subject"])) for row in rows]


def open_card_details(db: sqlite3.Connection, handle: str | None, limit: int) -> list[CardRow]:
    """Open cards with goal and position, most recently updated first; just `handle` if given."""
    return card_rows(
        db.execute(
            "SELECT handle, title, goal, position, review_at, over_cap, updated_at FROM cards "
            "WHERE state = 'open' AND (? IS NULL OR handle = ?) "
            "ORDER BY updated_at DESC, handle LIMIT ?",
            (handle, handle, limit),
        )
    )


@dataclass(frozen=True)
class ClosedAction:
    title: str
    state: str
    outcome: str | None
    closed_at: str
    card_title: str


def closed_actions_between(
    db: sqlite3.Connection, start: str, end: str, limit: int
) -> list[ClosedAction]:
    """Actions done or dropped in `[start, end)`, newest first, with their card's title."""
    rows = db.execute(
        "SELECT a.title, a.state, a.outcome, a.closed_at, c.title AS card_title "
        f"FROM {ACTIONS_WITH_CARD} WHERE a.state IN ('done', 'dropped') "
        "AND a.closed_at >= ? AND a.closed_at < ? ORDER BY a.closed_at DESC, a.handle LIMIT ?",
        (start, end, limit),
    )
    return [ClosedAction(*row) for row in rows]
