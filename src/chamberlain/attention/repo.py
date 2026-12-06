"""Queries and updates for attention's tables (S-4).

Contract: docs/contracts/09-storage.md (S-3, S-4), 07-attention.md (A-8).
Only `sessions`, `events`, `guidance_deliveries`, `source_health`, `mail_watermarks`, `mail_sync`,
`mail_sync_folders` and `mail_seen` are written.
"""

import json
import sqlite3
from collections.abc import Iterable
from dataclasses import asdict, astuple, dataclass

from chamberlain.attention.models import (
    EventAttrs,
    EventDraft,
    EventRow,
    Held,
    MailBatch,
    MailGap,
    SessionRow,
)
from chamberlain.domain.capabilities import HealthState
from chamberlain.domain.events import EventKind, EventState
from chamberlain.domain.mail import message_key
from chamberlain.store.db import (
    chunked,
    exists,
    fetch_one,
    insert,
    insert_many,
    placeholders,
    scalar,
    transaction,
    upsert,
)

_EVENT_COLUMNS = (
    "handle, kind, subject, dedupe_key, priority, summary, attrs_json, state, detected_at, "
    "delivered_at, delivered_to, closed_at, quiet_until"
)


def _event(row: sqlite3.Row) -> EventRow:
    """`_EVENT_COLUMNS` in the order of `EventRow`'s fields."""
    handle, kind, subject, key, priority, summary, attrs, state, *times = row
    return EventRow(
        handle,
        EventKind(kind),
        subject,
        key,
        priority,
        summary,
        EventAttrs.model_validate_json(attrs),
        EventState(state),
        *times,
    )


_SESSION_COLUMNS = "handle, agent, purpose, started_at, last_seen_at, ended_at"


# --- sessions ---------------------------------------------------------------


def insert_session(db: sqlite3.Connection, handle: str, agent: str, purpose: str, now: str) -> None:
    insert(
        db,
        "sessions",
        {
            "handle": handle,
            "agent": agent,
            "purpose": purpose,
            "started_at": now,
            "last_seen_at": now,
        },
    )


def _session(row: sqlite3.Row) -> SessionRow:
    return SessionRow(*row)


def get_session(db: sqlite3.Connection, handle: str) -> SessionRow | None:
    return fetch_one(
        db, f"SELECT {_SESSION_COLUMNS} FROM sessions WHERE handle = ?", (handle,), _session
    )


def touch_session(db: sqlite3.Connection, handle: str, now: str) -> None:
    db.execute(
        "UPDATE sessions SET last_seen_at = ? WHERE handle = ? AND ended_at IS NULL",
        (now, handle),
    )


def active_sessions(db: sqlite3.Connection, agent: str, purpose: str) -> list[SessionRow]:
    rows = db.execute(
        f"SELECT {_SESSION_COLUMNS} FROM sessions "
        "WHERE agent = ? AND purpose = ? AND ended_at IS NULL",
        (agent, purpose),
    )
    return [SessionRow(*r) for r in rows]


def idle_sessions(db: sqlite3.Connection, before: str) -> list[str]:
    rows = db.execute(
        "SELECT handle FROM sessions WHERE ended_at IS NULL AND last_seen_at < ?", (before,)
    )
    return [r["handle"] for r in rows]


def end_session(db: sqlite3.Connection, handle: str, now: str) -> None:
    """End a session and drop its guidance ledger (A-10). The row stays for memory's reaper."""
    db.execute(
        "UPDATE sessions SET ended_at = ? WHERE handle = ? AND ended_at IS NULL", (now, handle)
    )
    db.execute("DELETE FROM guidance_deliveries WHERE session = ?", (handle,))


def purge_ended_sessions(db: sqlite3.Connection, before: str) -> int:
    cursor = db.execute(
        "DELETE FROM sessions WHERE ended_at IS NOT NULL AND ended_at < ?", (before,)
    )
    return cursor.rowcount


def scheduled_pass_in_progress(db: sqlite3.Connection) -> bool:
    """True while a scheduled session is still working its pass (a chat never counts).

    A scheduled session whose run already has a report (or ended without one) no longer
    holds the wake signal, so the next due pass can start without waiting for it to idle out.
    """
    return exists(
        db,
        "SELECT 1 FROM sessions WHERE purpose = 'scheduled' AND ended_at IS NULL "
        "AND handle NOT IN (SELECT session FROM runs WHERE session IS NOT NULL "
        "AND state IN ('finished', 'incomplete', 'missed')) LIMIT 1",
    )


# --- guidance ledger --------------------------------------------------------


def delivered_versions(db: sqlite3.Connection, session: str) -> dict[tuple[str, str], int]:
    rows = db.execute(
        "SELECT rule_id, scope_key, version FROM guidance_deliveries WHERE session = ?", (session,)
    )
    return {(r["rule_id"], r["scope_key"]): r["version"] for r in rows}


def record_delivery(
    db: sqlite3.Connection, session: str, rule_id: str, version: int, scope_key: str, now: str
) -> None:
    upsert(
        db,
        "guidance_deliveries",
        {
            "session": session,
            "rule_id": rule_id,
            "version": version,
            "scope_key": scope_key,
            "delivered_at": now,
        },
        key=("session", "rule_id", "scope_key"),
    )


# --- staged passes: progress rides on the guidance ledger (docs/contracts/07-attention.md) ----

STAGE_OFFER = "stage.offer"
"""Scope: an event handle offered under a stage; the version is the stage's number in the plan."""
STAGE_ROLLED = "stage.rolled"
"""Scope: an event handle left undecided after a re-ask, now waiting for the report stage."""
STAGE_BEGUN = "stage.begun"
STAGE_ASKED = "stage.asked"
STAGE_DONE = "stage.done"
STAGE_DIGEST = "stage.digest"
"""Scope `report`: the digest of what the pass did is given once, on the stage's first call."""
"""Scope: a plan entry's key (`runs/stages.py`)."""


def stage_scopes(db: sqlite3.Connection, session: str, rule_id: str) -> set[str]:
    rows = db.execute(
        "SELECT scope_key FROM guidance_deliveries WHERE session = ? AND rule_id = ?",
        (session, rule_id),
    )
    return {r["scope_key"] for r in rows}


def mark_stage(
    db: sqlite3.Connection, session: str, rule_id: str, scope: str, now: str, version: int = 1
) -> bool:
    """Record a stage mark; False when it was already there."""
    cursor = insert(
        db,
        "guidance_deliveries",
        {
            "session": session,
            "rule_id": rule_id,
            "version": version,
            "scope_key": scope,
            "delivered_at": now,
        },
        or_ignore=True,
    )
    return cursor.rowcount == 1


def record_stage_offers(
    db: sqlite3.Connection, session: str, number: int, handles: list[str], now: str
) -> None:
    for handle in handles:
        record_delivery(db, session, STAGE_OFFER, number, handle, now)


def stage_undecided(db: sqlite3.Connection, session: str, number: int) -> list[EventRow]:
    """Events offered under this stage that the agent has not marked handled."""
    rows = db.execute(
        f"SELECT {_EVENT_COLUMNS} FROM events WHERE state IN ('new', 'delivered') "
        "AND handle IN (SELECT scope_key FROM guidance_deliveries "
        "WHERE session = ? AND rule_id = ? AND version = ?) "
        "ORDER BY priority DESC, detected_at, dedupe_key",
        (session, STAGE_OFFER, number),
    )
    return [_event(r) for r in rows]


def session_left_open(db: sqlite3.Connection, session: str) -> list[tuple[EventRow, bool]]:
    """Events this session was shown (or that rolled over from a stage) and has not handled,
    with whether each rolled over. The digest at the report stage lists them (A-42)."""
    rows = db.execute(
        f"SELECT {_EVENT_COLUMNS}, handle IN (SELECT scope_key FROM guidance_deliveries "
        "WHERE session = ?1 AND rule_id = ?2) AS rolled FROM events WHERE state IN "
        "('new', 'delivered') AND (delivered_to = ?1 OR handle IN (SELECT scope_key FROM "
        "guidance_deliveries WHERE session = ?1 AND rule_id = ?2)) "
        "ORDER BY priority DESC, detected_at, dedupe_key",
        (session, STAGE_ROLLED),
    )
    return [(_event(r[:-1]), bool(r["rolled"])) for r in rows]


def roll_stage_offers(db: sqlite3.Connection, session: str, handles: list[str], now: str) -> None:
    """Hand undecided events on: they become unseen again, but only the report stage takes them."""
    for handle in handles:
        db.execute(
            "DELETE FROM guidance_deliveries WHERE session = ? AND rule_id = ? AND scope_key = ?",
            (session, STAGE_OFFER, handle),
        )
        record_delivery(db, session, STAGE_ROLLED, 1, handle, now)
        db.execute("UPDATE events SET delivered_to = NULL WHERE handle = ?", (handle,))


# --- events -----------------------------------------------------------------


def owner_answers(db: sqlite3.Connection, after: str) -> list[str]:
    """Answers kept in actions, discovered through the viewer's audit record."""
    return [
        str(row["handle"])
        for row in db.execute(
            "SELECT a.handle FROM audit_log AS logged "
            "JOIN actions AS a ON a.handle = logged.subject "
            "WHERE logged.actor = 'human:viewer' AND logged.kind = 'owner.action.answer' "
            "AND logged.at >= ? ORDER BY logged.at, logged.seq",
            (after,),
        )
    ]


def live_events(db: sqlite3.Connection) -> list[EventRow]:
    rows = db.execute(f"SELECT {_EVENT_COLUMNS} FROM events WHERE state IN ('new', 'delivered')")
    return [_event(r) for r in rows]


def current_calendar_conflicts(db: sqlite3.Connection) -> list[EventRow]:
    """Calendar clashes still detected, including ones the agent has seen."""
    rows = db.execute(
        f"SELECT {_EVENT_COLUMNS} FROM events WHERE kind = 'calendar.conflict' "
        "AND state IN ('new', 'delivered', 'handled') ORDER BY dedupe_key"
    )
    return [_event(r) for r in rows]


def handled_by_key(db: sqlite3.Connection) -> dict[str, EventRow]:
    rows = db.execute(
        f"SELECT {_EVENT_COLUMNS} FROM events WHERE state = 'handled' ORDER BY closed_at"
    )
    return {r["dedupe_key"]: _event(r) for r in rows}


def get_event(db: sqlite3.Connection, handle: str) -> EventRow | None:
    return fetch_one(db, f"SELECT {_EVENT_COLUMNS} FROM events WHERE handle = ?", (handle,), _event)


def events_by_subject(db: sqlite3.Connection, subjects: list[str]) -> list[EventRow]:
    if not subjects:
        return []
    marks = placeholders(subjects)
    rows = db.execute(
        f"SELECT {_EVENT_COLUMNS} FROM events WHERE state IN ('new', 'delivered') "
        f"AND subject IN ({marks})",
        subjects,
    )
    return [_event(r) for r in rows]


def events_by_handles(db: sqlite3.Connection, handles: list[str]) -> list[EventRow]:
    if not handles:
        return []
    marks = placeholders(handles)
    rows = db.execute(f"SELECT {_EVENT_COLUMNS} FROM events WHERE handle IN ({marks})", handles)
    return [_event(r) for r in rows]


def insert_event(db: sqlite3.Connection, handle: str, draft: EventDraft, now: str) -> None:
    insert(
        db,
        "events",
        {
            "handle": handle,
            "kind": draft.kind,
            "subject": draft.subject,
            "dedupe_key": draft.dedupe_key,
            "priority": draft.priority,
            "summary": draft.summary,
            "attrs_json": draft.attrs.model_dump_json(exclude_none=True),
            "state": "new",
            "detected_at": now,
        },
    )


def refresh_event(db: sqlite3.Connection, handle: str, draft: EventDraft) -> None:
    db.execute(
        "UPDATE events SET priority = ?, summary = ?, attrs_json = ? WHERE handle = ?",
        (draft.priority, draft.summary, draft.attrs.model_dump_json(exclude_none=True), handle),
    )


def expire_event(db: sqlite3.Connection, handle: str, now: str) -> None:
    db.execute(
        "UPDATE events SET state = 'expired', closed_at = ? WHERE handle = ? "
        "AND state IN ('new', 'delivered')",
        (now, handle),
    )


def expire_rotation_events(db: sqlite3.Connection, cards: Iterable[str], now: str) -> None:
    """A card that was checked or written no longer waits for its rotation decision."""
    for card in cards:
        db.execute(
            "UPDATE events SET state = 'expired', closed_at = ? WHERE kind = 'card.rotation_due' "
            "AND subject = ? AND state IN ('new', 'delivered')",
            (now, card),
        )
        # one the agent had marked handled is gone too, or a resumed pass would offer it again
        db.execute(
            "DELETE FROM events WHERE kind = 'card.rotation_due' AND subject = ? "
            "AND state = 'handled'",
            (card,),
        )


def rotation_offered(db: sqlite3.Connection) -> list[str]:
    """Cards whose rotation decision has been offered and not yet made (handled or not)."""
    rows = db.execute(
        "SELECT DISTINCT subject FROM events WHERE kind = 'card.rotation_due' "
        "AND state IN ('new', 'delivered', 'handled') AND subject IS NOT NULL ORDER BY subject"
    )
    return [str(r["subject"]) for r in rows]


def rotation_pending(db: sqlite3.Connection, card: str) -> bool:
    """The card has a rotation decision waiting (an event the agent has been offered)."""
    return exists(
        db,
        "SELECT 1 FROM events WHERE kind = 'card.rotation_due' AND subject = ? "
        "AND state IN ('new', 'delivered')",
        (card,),
    )


def expire_label_events(db: sqlite3.Connection, identity: str, now: str) -> None:
    """An event that has its category no longer needs one (its key ends in its identity)."""
    db.execute(
        "UPDATE events SET state = 'expired', closed_at = ? WHERE kind = 'calendar.label_needed' "
        "AND dedupe_key LIKE ? AND state IN ('new', 'delivered')",
        (now, f"%:{identity}"),
    )


def delete_event(db: sqlite3.Connection, handle: str) -> None:
    db.execute("DELETE FROM events WHERE handle = ?", (handle,))


def mark_handled(db: sqlite3.Connection, handle: str, now: str, quiet_until: str | None) -> None:
    db.execute(
        "UPDATE events SET state = 'handled', closed_at = ?, quiet_until = ? WHERE handle = ? "
        "AND state IN ('new', 'delivered')",
        (now, quiet_until, handle),
    )


def mark_delivered(db: sqlite3.Connection, handle: str, session: str, now: str) -> None:
    db.execute(
        "UPDATE events SET state = 'delivered', delivered_at = ?, delivered_to = ? "
        "WHERE handle = ? AND state IN ('new', 'delivered')",
        (now, session, handle),
    )


def candidates(
    db: sqlite3.Connection, session: str, limit: int, *, min_priority: int = 0
) -> list[EventRow]:
    """Live events this session has not been shown, best first (A-9, A-15)."""
    rows = db.execute(
        f"SELECT {_EVENT_COLUMNS} FROM events WHERE state IN ('new', 'delivered') "
        "AND (delivered_to IS NULL OR delivered_to <> ?) AND priority >= ? "
        "ORDER BY priority DESC, detected_at, dedupe_key LIMIT ?",
        (session, min_priority, limit),
    )
    return [_event(r) for r in rows]


def count_candidates(db: sqlite3.Connection, session: str) -> int:
    return scalar(
        db,
        "SELECT COUNT(*) FROM events WHERE state IN ('new', 'delivered') "
        "AND (delivered_to IS NULL OR delivered_to <> ?)",
        (session,),
    )


def has_delivered_mail(db: sqlite3.Connection, session: str) -> bool:
    return exists(
        db,
        "SELECT 1 FROM events WHERE kind = 'mail.new_unmatched' AND delivered_to = ? LIMIT 1",
        (session,),
    )


def count_undelivered(db: sqlite3.Connection) -> int:
    """Events no session has been shown. Upkeep work (rotation, labels) is raised only for a pass
    that is starting, so leftovers of a finished pass never wake another one."""
    return scalar(
        db,
        "SELECT COUNT(*) FROM events WHERE state = 'new' "
        "AND kind NOT IN ('card.rotation_due', 'calendar.label_needed')",
    )


def trim_terminal(db: sqlite3.Connection, before: str) -> None:
    """Drop old terminal rows. A handled row that still suppresses (A-3) is kept."""
    db.execute("DELETE FROM events WHERE state = 'expired' AND closed_at < ?", (before,))
    db.execute(
        "DELETE FROM events WHERE state = 'handled' AND quiet_until IS NOT NULL "
        "AND quiet_until < ?",
        (before,),
    )


# --- source health ----------------------------------------------------------


def write_health(
    db: sqlite3.Connection,
    source: str,
    state: HealthState,
    checked_at: str,
    fresh_as_of: str | None,
    fix: str | None = None,
) -> bool:
    """Record health for a source that has a `sources` row; False when it has none. `fix` is
    kept only with `sign_in_needed`: any other state clears it."""
    fix = fix if state is HealthState.SIGN_IN_NEEDED else None
    return bool(
        db.execute(
            "INSERT INTO source_health (source_id, state, checked_at, fresh_as_of, fix) "
            "SELECT id, ?, ?, ?, ? FROM sources WHERE id = ? "
            "ON CONFLICT (source_id) DO UPDATE SET state = excluded.state, "
            "checked_at = excluded.checked_at, fresh_as_of = excluded.fresh_as_of, "
            "fix = excluded.fix",
            (state.value, checked_at, fresh_as_of, fix, source),
        ).rowcount
    )


@dataclass(frozen=True)
class Health:
    state: HealthState
    checked_at: str
    fresh_as_of: str | None
    fix: str | None = None


def health_rows(db: sqlite3.Connection) -> dict[str, Health]:
    rows = db.execute("SELECT source_id, state, checked_at, fresh_as_of, fix FROM source_health")
    return {
        r["source_id"]: Health(HealthState(r["state"]), r["checked_at"], r["fresh_as_of"], r["fix"])
        for r in rows
    }


@dataclass(frozen=True)
class SignInNeeded:
    source: str
    label: str
    kind: str
    """The binding's kind: `google`, `caldav`, ..."""
    account: str
    """The Google account or the CalDAV user name; empty when the binding names none."""
    fix: str | None


def sign_in_needed(db: sqlite3.Connection) -> list[SignInNeeded]:
    """Enabled sources whose last check said the owner must sign in again, with their fix."""
    rows = db.execute(
        "SELECT s.id, s.label, s.binding_json, h.fix FROM source_health h "
        "JOIN sources s ON s.id = h.source_id "
        "WHERE h.state = 'sign_in_needed' AND s.state = 'enabled' ORDER BY s.id"
    )
    found: list[SignInNeeded] = []
    for r in rows:
        binding = json.loads(r["binding_json"] or "{}")
        account = binding.get("account") or binding.get("username") or ""
        found.append(
            SignInNeeded(
                r["id"], r["label"] or r["id"], str(binding.get("kind", "")), account, r["fix"]
            )
        )
    return found


def untriaged_mail(db: sqlite3.Connection) -> int:
    """Messages waiting for a decision, deferred ones included: a new pass offers those again."""
    return scalar(db, "SELECT COUNT(*) FROM mail_seen WHERE triaged = 0")


def pending_mail(db: sqlite3.Connection) -> int:
    """Messages waiting for a decision and not deferred to the next pass."""
    return scalar(db, "SELECT COUNT(*) FROM mail_seen WHERE triaged = 0 AND deferred = 0")


# --- mail watermark and the batch awaiting triage (0060, 0120) ----------------------------


@dataclass(frozen=True)
class Watermark:
    covered_through: str
    watching_since: str
    scan_started_at: str | None
    """Set while a scan is unfinished: the instant it began, which becomes the watermark."""
    scan_from: str | None
    """Oldest-first frontier of an unfinished scan: mail dated before it has been seen."""
    scan_width: int | None
    """Seconds per slice of an unfinished scan that had to be narrowed."""
    held: Held | None


def watermark(db: sqlite3.Connection, source: str) -> Watermark | None:
    row = db.execute(
        "SELECT covered_through, watching_since, scan_started_at, scan_from, scan_width, "
        "held_from, held_to, held_state, held_estimate, held_width "
        "FROM mail_watermarks WHERE source_id = ?",
        (source,),
    ).fetchone()
    if row is None:
        return None
    *scan, held_from, held_to, held_state, held_estimate, held_width = row
    held = (
        None
        if held_from is None
        else Held(held_from, held_to, held_state, held_estimate, held_width)
    )
    return Watermark(scan[0], scan[1], scan[2], scan[3], scan[4], held)


def begin_watching(db: sqlite3.Connection, source: str, through: str, now: str) -> None:
    insert(
        db,
        "mail_watermarks",
        {"source_id": source, "covered_through": through, "watching_since": now},
        or_ignore=True,
    )


def save_scan(
    db: sqlite3.Connection,
    source: str,
    *,
    through: str,
    started: str | None,
    frontier: str | None,
    width: int | None,
    gap: tuple[str, str] | None,
) -> None:
    db.execute(
        "UPDATE mail_watermarks SET covered_through = ?, scan_started_at = ?, scan_from = ?, "
        "scan_width = ?, gap_from = ?, gap_to = ? WHERE source_id = ?",
        (through, started, frontier, width, *(gap or (None, None)), source),
    )


def save_held(db: sqlite3.Connection, source: str, held: Held | None) -> None:
    db.execute(
        "UPDATE mail_watermarks SET held_from = ?, held_to = ?, held_state = ?, "
        "held_estimate = ?, held_width = ? WHERE source_id = ?",
        (*(astuple(held) if held else (None,) * 5), source),
    )


def held_state(db: sqlite3.Connection, source: str, state: str) -> None:
    db.execute("UPDATE mail_watermarks SET held_state = ? WHERE source_id = ?", (state, source))


def seen_keys(db: sqlite3.Connection, source: str, keys: list[str]) -> set[str]:
    found: set[str] = set()
    for chunk in chunked(keys):
        marks = placeholders(chunk)
        rows = db.execute(
            f"SELECT message_key FROM mail_seen WHERE source_id = ? AND message_key IN ({marks})",
            (source, *chunk),
        )
        found.update(r["message_key"] for r in rows)
    return found


def add_seen(
    db: sqlite3.Connection,
    source: str,
    now: str,
    rows: Iterable[tuple[str, str, str, str, str | None, bool]],
) -> None:
    """One row per message, as (key, locator, handle, received, suggested card, sent).

    Sent mail with no suggested card needs no triage."""
    insert_many(
        db,
        "mail_seen",
        (
            "source_id",
            "locator",
            "handle",
            "received_at",
            "first_seen_at",
            "suggested_card",
            "message_key",
            "sent",
            "triaged",
        ),
        (
            (
                source,
                locator,
                handle,
                received,
                now,
                suggested,
                key,
                sent,
                sent and suggested is None,
            )
            for key, locator, handle, received, suggested, sent in rows
        ),
        or_ignore=True,
    )


def prune_seen(db: sqlite3.Connection, source: str, before: str, decision_before: str) -> None:
    """Keep pending mail and recent decisions, in addition to rows needed by scan overlap."""
    db.execute(
        "DELETE FROM mail_seen WHERE source_id = ? AND received_at < ? AND triaged = 1 "
        "AND COALESCE(decided_at, first_seen_at) < ?",
        (source, before, decision_before),
    )


def mail_batches(db: sqlite3.Connection) -> list[MailBatch]:
    rows = db.execute(
        "SELECT s.source_id, COUNT(*), MIN(s.received_at), "
        "COALESCE(SUM(c.handle IS NOT NULL), 0), s.sent "
        "FROM mail_seen s LEFT JOIN cards c ON c.handle = s.suggested_card AND c.state = 'open' "
        "WHERE s.triaged = 0 AND s.deferred = 0 "
        "GROUP BY s.source_id, s.sent ORDER BY s.source_id, s.sent"
    )
    return [
        MailBatch(source, n, oldest, suggested, bool(sent))
        for source, n, oldest, suggested, sent in rows
    ]


def stamp_delivered(
    db: sqlite3.Connection, source: str, event: str, *, sent: bool, session: str | None = None
) -> None:
    """Remember which pending rows a delivered batch actually covered."""
    db.execute(
        "UPDATE mail_seen SET delivered_event = ?, delivered_session = ? "
        "WHERE source_id = ? AND sent = ? AND triaged = 0 AND deferred = 0 "
        "AND (delivered_event IS NULL OR delivered_event = ? OR delivered_event NOT IN "
        "(SELECT handle FROM events WHERE state IN ('new', 'delivered')))",
        (event, session, source, int(sent), event),
    )


def defer_delivered(db: sqlite3.Connection, event: str) -> None:
    """Quiet the offered rows until the next scheduled pass. This records no decisions."""
    db.execute(
        "UPDATE mail_seen SET deferred = 1 WHERE delivered_event = ? AND triaged = 0",
        (event,),
    )


def shown_undecided_mail(db: sqlite3.Connection, session: str) -> int:
    """Messages this session was shown and has not decided, deferred ones included."""
    return scalar(
        db, "SELECT COUNT(*) FROM mail_seen WHERE triaged = 0 AND delivered_session = ?", (session,)
    )


def reoffer_shown_mail(db: sqlite3.Connection, session: str) -> None:
    """Make the batches this session was shown, with messages still undecided, offerable to it
    again: the next mail part takes them up."""
    db.execute(
        "UPDATE mail_seen SET deferred = 0 WHERE delivered_session = ? AND triaged = 0", (session,)
    )
    db.execute(
        "UPDATE events SET delivered_to = NULL WHERE kind = 'mail.new_unmatched' "
        "AND delivered_to = ? AND state IN ('new', 'delivered')",
        (session,),
    )


def release_deferred_mail(db: sqlite3.Connection) -> None:
    db.execute(
        "UPDATE mail_seen SET deferred = 0, delivered_event = NULL, delivered_session = NULL "
        "WHERE deferred = 1"
    )


def mail_decision_row(db: sqlite3.Connection, handle: str) -> sqlite3.Row | None:
    """Use the tracked ref, or another physical copy of the same source's message."""
    ref = db.execute(
        "SELECT source_id, locator, internet_message_id FROM refs "
        "WHERE handle = ? AND kind = 'message'",
        (handle,),
    ).fetchone()
    if ref is None:
        return None
    key = message_key(ref["internet_message_id"] or "", ref["locator"])
    return db.execute(
        "SELECT seq FROM mail_seen WHERE source_id = ? AND (handle = ? OR message_key = ?) "
        "ORDER BY (handle = ?) DESC LIMIT 1",
        (ref["source_id"], handle, key, handle),
    ).fetchone()


def pending_mail_keys(
    db: sqlite3.Connection,
    source: str,
    sent: bool,
    since: str | None,
    until: str | None,
    limit: int,
) -> dict[str, str]:
    """Still-actionable identities and dates, oldest first to avoid starving old work."""
    rows = db.execute(
        "SELECT message_key, received_at FROM mail_seen "
        "WHERE source_id = ? AND sent = ? AND triaged = 0 AND deferred = 0 "
        "AND (? IS NULL OR received_at >= ?) AND (? IS NULL OR received_at <= ?) "
        "ORDER BY received_at, seq LIMIT ?",
        (source, int(sent), since, since, until, until, limit),
    )
    return dict(rows)


def save_mail_decision(
    db: sqlite3.Connection, seq: int, disposition: str, now: str, session: str
) -> None:
    db.execute(
        "UPDATE mail_seen SET triaged = 1, deferred = 0, disposition = ?, decided_at = ?, "
        "decided_session = ? WHERE seq = ? AND disposition IS NOT ?",
        (disposition, now, session, seq, disposition),
    )


@dataclass(frozen=True)
class ReportRead:
    seq: int
    source: str
    handle: str
    operation: str | None


def stage_report_reads(db: sqlite3.Connection, run: str, session: str) -> None:
    """Snapshot eligible decisions at report keep, before later calls can change them."""
    db.execute(
        "UPDATE mail_seen SET report_read_run = ?, report_read_operation = NULL "
        "WHERE delivered_session = ? AND decided_session = ? AND sent = 0 "
        "AND disposition IN ('linked', 'handled', 'dismissed') "
        "AND read_marked_at IS NULL AND report_read_run IS NULL",
        (run, session, session),
    )


def pending_report_reads(db: sqlite3.Connection) -> list[ReportRead]:
    return [
        ReportRead(*row)
        for row in db.execute(
            "SELECT s.seq, s.source_id, s.handle, s.report_read_operation "
            "FROM mail_seen s JOIN runs r ON s.report_read_run = r.handle "
            "WHERE s.report_read_run IS NOT NULL AND r.state = 'finished' ORDER BY s.seq"
        )
    ]


def link_report_reads(db: sqlite3.Connection, seqs: list[int], operation: str) -> bool:
    """Attach a journal record before calling do, or leave a racing batch untouched."""
    marks = placeholders(seqs)
    where = f"seq IN ({marks}) AND report_read_run IS NOT NULL AND report_read_operation IS NULL"
    with transaction(db):
        if db.execute(f"SELECT count(*) FROM mail_seen WHERE {where}", seqs).fetchone()[0] != len(
            seqs
        ):
            return False
        db.execute(
            f"UPDATE mail_seen SET report_read_operation = ? WHERE {where}", [operation, *seqs]
        )
    return True


def finish_report_read(
    db: sqlite3.Connection, seq: int, operation: str | None, marked_at: str | None
) -> None:
    db.execute(
        "UPDATE mail_seen SET report_read_run = NULL, report_read_operation = NULL, "
        "read_marked_at = COALESCE(read_marked_at, ?) "
        "WHERE seq = ? AND report_read_operation IS ?",
        (marked_at, seq, operation),
    )


def mail_gaps(db: sqlite3.Connection) -> list[MailGap]:
    rows = db.execute(
        "SELECT source_id, gap_from, gap_to FROM mail_watermarks WHERE gap_from IS NOT NULL"
    )
    return [MailGap(*r) for r in rows]


def mail_held(db: sqlite3.Connection) -> list[tuple[str, Held]]:
    rows = db.execute(
        "SELECT source_id, held_from, held_to, held_state, held_estimate, held_width "
        "FROM mail_watermarks WHERE held_from IS NOT NULL ORDER BY source_id"
    )
    return [(r[0], Held(*r[1:])) for r in rows]


# --- mail folder sync (0150) ---------------------------------------------------------------


@dataclass(frozen=True)
class SyncFolder:
    """What the harness knows about one folder the scan reads."""

    folder_id: str
    name: str
    role: str
    synced_at: str | None
    """When the client last said this folder was in sync; None if it never did."""
    attempted_at: str
    failure: str
    """Empty, or why the last attempt did not finish."""
    catchup_from: str | None
    """Set when the folder failed to sync: mail in it dated from here on is read on its own once
    it syncs again, because the scan's watermark may have moved past it meanwhile."""


def sync_folder_rows(db: sqlite3.Connection, source: str) -> list[SyncFolder]:
    rows = db.execute(
        "SELECT folder_id, name, role, synced_at, attempted_at, failure, catchup_from "
        "FROM mail_sync_folders WHERE source_id = ? ORDER BY folder_id",
        (source,),
    )
    return [SyncFolder(*r) for r in rows]


def save_sync_folder(db: sqlite3.Connection, source: str, row: SyncFolder) -> None:
    upsert(
        db,
        "mail_sync_folders",
        {"source_id": source, **asdict(row)},
        key=("source_id", "folder_id"),
    )


def drop_sync_folders(db: sqlite3.Connection, source: str, keep: list[str]) -> None:
    """Forget folders the scan no longer reads (deleted, or now a skipped role)."""
    marks = placeholders(keep)
    db.execute(
        f"DELETE FROM mail_sync_folders WHERE source_id = ? AND folder_id NOT IN ({marks})",
        (source, *keep),
    )


def set_catchup(
    db: sqlite3.Connection, source: str, folder_id: str, catchup_from: str | None
) -> None:
    db.execute(
        "UPDATE mail_sync_folders SET catchup_from = ? WHERE source_id = ? AND folder_id = ?",
        (catchup_from, source, folder_id),
    )


def _sync_state(row: sqlite3.Row) -> tuple[str | None, str]:
    return row["complete_at"], row["attempted_at"]


def sync_state(db: sqlite3.Connection, source: str) -> tuple[str | None, str] | None:
    """`(complete_at, attempted_at)`: the last time every folder was in sync, and the last try."""
    return fetch_one(
        db,
        "SELECT complete_at, attempted_at FROM mail_sync WHERE source_id = ?",
        (source,),
        _sync_state,
    )


def save_sync_state(
    db: sqlite3.Connection, source: str, complete_at: str | None, attempted_at: str
) -> None:
    upsert(
        db,
        "mail_sync",
        {"source_id": source, "complete_at": complete_at, "attempted_at": attempted_at},
        key=("source_id",),
    )


def sync_failures(db: sqlite3.Connection) -> list[tuple[str, SyncFolder]]:
    """Every folder whose last sync did not finish, by source."""
    rows = db.execute(
        "SELECT source_id, folder_id, name, role, synced_at, attempted_at, failure, "
        "catchup_from FROM mail_sync_folders WHERE failure <> '' ORDER BY source_id, folder_id"
    )
    return [(r[0], SyncFolder(*r[1:])) for r in rows]


def count_live_events(db: sqlite3.Connection) -> int:
    return scalar(db, "SELECT count(*) FROM events WHERE state IN ('new', 'delivered')")
