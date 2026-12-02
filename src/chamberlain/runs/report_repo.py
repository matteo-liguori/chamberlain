"""SQL of the pass report, the important appointments and the local events (S-4).

Contract: docs/contracts/09-storage.md. Tables written here: `run_reports`, `local_events`. All
else is read only (S-3): sources, source health, mail watermarks, operations, grants, cards and
actions belong to other tracks. Callers wrap writes in `store.db.transaction`.
"""

import json
import sqlite3
from dataclasses import dataclass

from chamberlain.domain.operations import MAY_HAVE_HAPPENED_STATES, outside_details
from chamberlain.writes.delivery_check import ACTOR as DELIVERY_CHECK_ACTOR

Row = sqlite3.Row


# --- the harness part of a report, kept when the pass settled ------------------------------------


def put_run_report(db: sqlite3.Connection, run: str, composed_at: str, report_json: str) -> None:
    db.execute(
        "INSERT INTO run_reports (run, composed_at, report_json) VALUES (?, ?, ?) "
        "ON CONFLICT (run) DO NOTHING",
        (run, composed_at, report_json),
    )


def freeze_run_report(db: sqlite3.Connection, run: str, frozen_at: str, report_json: str) -> bool:
    """Replace the snapshot once, when the next pass starts. False when it was frozen already."""
    return (
        db.execute(
            "INSERT INTO run_reports (run, composed_at, report_json, frozen_at) "
            "VALUES (?, ?, ?, ?) ON CONFLICT (run) DO UPDATE SET "
            "composed_at = excluded.composed_at, report_json = excluded.report_json, "
            "frozen_at = excluded.frozen_at "
            "WHERE run_reports.frozen_at IS NULL",
            (run, frozen_at, report_json, frozen_at),
        ).rowcount
        == 1
    )


def get_run_report(db: sqlite3.Connection, run: str) -> str | None:
    row = db.execute("SELECT report_json FROM run_reports WHERE run = ?", (run,)).fetchone()
    return None if row is None else str(row["report_json"])


def runs_with_stored_report(db: sqlite3.Connection, runs: list[str]) -> set[str]:
    """Which of these runs have a stored snapshot (one query, nothing parsed)."""
    rows = db.execute(
        "SELECT run FROM run_reports WHERE run IN (SELECT value FROM json_each(?))",
        (json.dumps(runs),),
    ).fetchall()
    return {str(row["run"]) for row in rows}


# --- what the harness writes about a pass: other tracks' tables, read only -----------------------


@dataclass(frozen=True)
class SourceFact:
    id: str
    kind: str
    label: str
    health: str | None
    checked_at: str | None
    fresh_as_of: str | None
    covered_through: str | None
    gap_from: str | None
    gap_to: str | None
    newest_mail: str | None


def source_facts(db: sqlite3.Connection, skip: frozenset[str] = frozenset()) -> list[SourceFact]:
    """Enabled mail and calendar sources, except `skip` (the live test's own)."""
    rows = db.execute(
        "SELECT s.id, s.kind, s.label, h.state AS health, h.checked_at, h.fresh_as_of, "
        "w.covered_through, w.gap_from, w.gap_to, "
        "(SELECT max(m.received_at) FROM mail_seen m WHERE m.source_id = s.id) AS newest_mail "
        "FROM sources s LEFT JOIN source_health h ON h.source_id = s.id "
        "LEFT JOIN mail_watermarks w ON w.source_id = s.id "
        "WHERE s.state = 'enabled' AND s.kind IN ('mail', 'calendar') ORDER BY s.kind DESC, s.id"
    )
    return [
        SourceFact(
            r["id"],
            r["kind"],
            r["label"],
            r["health"],
            r["checked_at"],
            r["fresh_as_of"],
            r["covered_through"],
            r["gap_from"],
            r["gap_to"],
            r["newest_mail"],
        )
        for r in rows
        if r["id"] not in skip
    ]


@dataclass(frozen=True)
class FilingFact:
    source: str
    kind: str
    state: str
    verified: bool
    count: int


def filing_facts(db: sqlite3.Connection, since: str) -> list[FilingFact]:
    """Mail filing operations since `since`, by source, kind, state and whether verified."""
    rows = db.execute(
        "SELECT source_id, kind, state, (client_verified OR server_verified) AS verified, "
        "count(*) AS n FROM operations WHERE kind IN ('mail.move', 'mail.trash', "
        "'mail.mark_read') AND created_at >= ? GROUP BY source_id, kind, state, verified "
        "ORDER BY source_id, kind",
        (since,),
    )
    return [
        FilingFact(r["source_id"], r["kind"], r["state"], bool(r["verified"]), int(r["n"]))
        for r in rows
    ]


@dataclass(frozen=True)
class OutsideFact:
    state: str
    where: str
    what: str
    card_title: str | None
    reported: str


def outside_facts(
    db: sqlite3.Connection, since: str, until: str | None = None
) -> list[OutsideFact]:
    """Outside actions of the pass: what the assistant was allowed to do outside (W-47)."""
    rows = db.execute(
        "SELECT o.state, o.intent_json, o.receipt_json, c.title AS card_title FROM operations o "
        "LEFT JOIN cards c ON c.handle = o.card WHERE o.kind = 'outside.action' "
        "AND o.state <> 'proposed' AND COALESCE(o.settled_at, o.created_at) >= ? "
        "AND (? IS NULL OR COALESCE(o.settled_at, o.created_at) <= ?) "
        "ORDER BY o.created_at, o.handle",
        (since, until, until),
    )
    found: list[OutsideFact] = []
    for r in rows:
        where, what, reported = outside_details(r["intent_json"], r["receipt_json"])
        found.append(OutsideFact(r["state"], where, what, r["card_title"], reported))
    return found


@dataclass(frozen=True)
class ChangeFact:
    source: str
    kind: str
    state: str
    detail: str
    count: int
    failed: int


def change_facts(db: sqlite3.Connection, since: str, until: str) -> list[ChangeFact]:
    """Body-free current-pass outcomes. Count successful messages, not filing batches."""
    uncertain = tuple(sorted(MAY_HAVE_HAPPENED_STATES))
    marks = ",".join("?" for _ in uncertain)
    rows = db.execute(
        "SELECT o.source_id, o.kind, o.state, "
        "COALESCE(c.title, json_extract(o.intent_json, '$.subject'), "
        "json_extract(o.intent_json, '$.event.title'), '') AS detail, "
        "COALESCE(json_extract(o.receipt_json, '$.summary.items_ok'), 0) AS items_ok, "
        "COALESCE(json_extract(o.receipt_json, '$.summary.items_failed'), 0) AS items_failed "
        "FROM operations o LEFT JOIN cards c ON c.handle = o.card "
        "WHERE o.kind <> 'outside.action' AND ("
        " (o.state IN ('confirmed', 'failed_clean', 'confirmed_absent') "
        "AND o.settled_at BETWEEN ? AND ?) OR "
        f" (o.state IN ({marks}) AND o.dispatched_at BETWEEN ? AND ?)) "
        "AND NOT EXISTS (SELECT 1 FROM rehearsal_writes r WHERE r.operation = o.handle) "
        "AND NOT EXISTS (SELECT 1 FROM audit_log a WHERE a.subject = o.handle "
        "AND a.actor = ? AND a.kind = 'operation.dispatched') "
        "ORDER BY o.settled_at, o.dispatched_at, o.handle",
        (since, until, *uncertain, since, until, DELIVERY_CHECK_ACTOR),
    )
    return [
        ChangeFact(
            r["source_id"],
            r["kind"],
            r["state"],
            r["detail"],
            int(r["items_ok"]),
            int(r["items_failed"]),
        )
        for r in rows
    ]


def held_drafts(db: sqlite3.Connection) -> set[str]:
    """Action handles attached to a reply awaiting the owner's confirmation."""
    return {
        str(row["action"])
        for row in db.execute(
            "SELECT g.action FROM grants g WHERE g.action IS NOT NULL "
            "AND g.state = 'proposed' AND EXISTS (SELECT 1 FROM operations o "
            "WHERE o.source_id = g.source_id AND o.intent_sha256 = g.content_sha256 "
            "AND o.kind = 'mail.send' AND o.state = 'proposed')"
        )
    }


@dataclass(frozen=True)
class ReviewGrant:
    handle: str
    title: str
    source: str
    review_at: str


@dataclass(frozen=True)
class OwnerAsk:
    action: str
    card: str
    title: str
    card_title: str
    since: str


def waiting_for_owner(db: sqlite3.Connection, now: str) -> list[OwnerAsk]:
    """Visible owner asks on open cards, oldest first."""
    rows = db.execute(
        "SELECT a.handle, a.card, a.title, c.title AS card_title, a.created_at FROM actions a "
        "JOIN cards c ON c.handle = a.card WHERE a.state = 'open' AND a.for_owner = 1 "
        "AND c.state = 'open' AND a.important = 0 "
        "AND (a.snooze_until IS NULL OR a.snooze_until <= ?) "
        "ORDER BY a.created_at, a.handle",
        (now,),
    )
    return [
        OwnerAsk(r["handle"], r["card"], r["title"], r["card_title"], r["created_at"]) for r in rows
    ]


def grants_due_for_review(db: sqlite3.Connection, now: str) -> list[ReviewGrant]:
    rows = db.execute(
        "SELECT handle, title, source_id, review_at FROM grants WHERE state IN "
        "('active', 'suspended') AND review_at IS NOT NULL AND review_at <= ? "
        "ORDER BY review_at, handle",
        (now,),
    )
    return [ReviewGrant(r["handle"], r["title"], r["source_id"], r["review_at"]) for r in rows]


# --- local events the owner adds in the viewer ---------------------------------------------------


@dataclass(frozen=True)
class LocalEventRow:
    id: str
    title: str
    location: str
    all_day: bool
    start_at: str
    end_at: str
    start_day: str
    end_day: str


def _local(row: sqlite3.Row) -> LocalEventRow:
    return LocalEventRow(
        row["id"],
        row["title"],
        row["location"],
        bool(row["all_day"]),
        row["start_at"],
        row["end_at"],
        row["start_day"],
        row["end_day"],
    )


def get_local_event(db: sqlite3.Connection, event_id: str) -> LocalEventRow | None:
    row = db.execute("SELECT * FROM local_events WHERE id = ?", (event_id,)).fetchone()
    return None if row is None else _local(row)


def insert_local_event(db: sqlite3.Connection, event: LocalEventRow, now: str) -> bool:
    cursor = db.execute(
        "INSERT OR IGNORE INTO local_events (id, title, location, all_day, start_at, end_at, "
        "start_day, end_day, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            event.id,
            event.title,
            event.location,
            int(event.all_day),
            event.start_at,
            event.end_at,
            event.start_day,
            event.end_day,
            now,
        ),
    )
    return cursor.rowcount == 1


def delete_local_event(db: sqlite3.Connection, event_id: str) -> int:
    return db.execute("DELETE FROM local_events WHERE id = ?", (event_id,)).rowcount


def local_events_between(
    db: sqlite3.Connection, first_day: str, until_day: str
) -> list[LocalEventRow]:
    """Events touching the days `[first_day, until_day)`."""
    rows = db.execute(
        "SELECT * FROM local_events WHERE start_day < ? AND end_day >= ? ORDER BY start_at, id",
        (until_day, first_day),
    )
    return [_local(r) for r in rows]


def delete_local_events_before(db: sqlite3.Connection, day: str) -> int:
    return db.execute("DELETE FROM local_events WHERE end_day < ?", (day,)).rowcount


# --- what one session did, for the digest at the start of the report stage (A-42) ----------------


@dataclass(frozen=True)
class CardTouch:
    handle: str
    title: str
    change: str
    """`created`, `closed` or `updated`."""
    outcome: str


def session_mail_decisions(db: sqlite3.Connection, session: str) -> dict[str, int]:
    """Messages this session decided, by disposition."""
    rows = db.execute(
        "SELECT disposition, count(*) AS n FROM mail_seen WHERE decided_session = ? "
        "AND disposition IN ('linked', 'handled', 'dismissed') GROUP BY disposition",
        (session,),
    )
    return {r["disposition"]: int(r["n"]) for r in rows}


def session_linked_cards(
    db: sqlite3.Connection, session: str, limit: int
) -> list[tuple[str, str, int]]:
    """The cards this session linked most messages to: handle, title, messages."""
    rows = db.execute(
        "SELECT c.handle, c.title, count(*) AS n FROM mail_seen m "
        "JOIN card_links l ON l.ref = m.handle JOIN cards c ON c.handle = l.card "
        "WHERE m.decided_session = ? AND m.disposition = 'linked' "
        "GROUP BY c.handle ORDER BY n DESC, c.handle LIMIT ?",
        (session, limit),
    )
    return [(r["handle"], r["title"], int(r["n"])) for r in rows]


def session_undecided_mail(db: sqlite3.Connection, session: str) -> int:
    """Messages shown to this session that still wait for a decision."""
    return int(
        db.execute(
            "SELECT count(*) FROM mail_seen WHERE delivered_session = ? AND triaged = 0 "
            "AND sent = 0",
            (session,),
        ).fetchone()[0]
    )


def cards_touched_since(db: sqlite3.Connection, since: str) -> list[CardTouch]:
    """Cards created, closed or changed since the session began, oldest handle first."""
    rows = db.execute(
        "SELECT handle, title, state, created_at, closed_at, COALESCE(outcome, '') AS outcome "
        "FROM cards WHERE created_at >= ?1 OR closed_at >= ?1 OR updated_at >= ?1 "
        "ORDER BY updated_at, handle",
        (since,),
    )
    found: list[CardTouch] = []
    for r in rows:
        if r["created_at"] >= since:
            change = "created"
        elif r["state"] == "closed" and (r["closed_at"] or "") >= since:
            change = "closed"
        else:
            change = "updated"
        found.append(CardTouch(r["handle"], r["title"], change, r["outcome"]))
    return found


def session_cards_kept(db: sqlite3.Connection, actor: str) -> list[tuple[str, str, str]]:
    """Cards the actor checked and kept in the rotation: handle, title, the reason it gave."""
    rows = db.execute(
        "SELECT a.subject, COALESCE(c.title, '') AS title, a.summary FROM audit_log a "
        "LEFT JOIN cards c ON c.handle = a.subject "
        "WHERE a.kind = 'card.checked' AND a.actor = ? ORDER BY a.seq",
        (actor,),
    )
    return [(r["subject"], r["title"], r["summary"].partition(": ")[2]) for r in rows]


def labels_set_since(db: sqlite3.Connection, since: str) -> dict[str, int]:
    """Calendar categories given since the session began, by category (never titles)."""
    rows = db.execute(
        "SELECT category, count(*) AS n FROM event_labels WHERE labelled_at >= ? "
        "GROUP BY category ORDER BY n DESC, category",
        (since,),
    )
    return {r["category"]: int(r["n"]) for r in rows}


def held_sends_since(db: sqlite3.Connection, since: str) -> int:
    """Replies written since then that wait for the owner's confirmation."""
    return int(
        db.execute(
            "SELECT count(*) FROM operations WHERE kind = 'mail.send' AND state = 'proposed' "
            "AND created_at >= ?",
            (since,),
        ).fetchone()[0]
    )
