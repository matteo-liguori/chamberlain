"""What each table is for: its data class, its one writer, and the system keys.

A test compares this with the live schema in both directions, so a
migration that adds a table must add it here, with a lifetime line in 06.
"""

import sqlite3
from enum import StrEnum

from chamberlain.ports.clock import Clock
from chamberlain.store.migrate import stamp


class DataClass(StrEnum):
    RECORDS = "records"
    EVIDENCE = "evidence"
    WORKING_SET = "working_set"
    EPHEMERAL = "ephemeral"
    SYSTEM = "system"


class Track(StrEnum):
    STORE = "store"
    APP = "app"
    MEMORY = "memory"
    ATTENTION = "attention"
    WRITES = "writes"
    RUNS = "runs"
    REVIEW = "review"
    ANY = "any"


_D = DataClass
_T = Track

TABLES: dict[str, tuple[DataClass, Track]] = {
    "schema_migrations": (_D.SYSTEM, _T.STORE),
    "system_state": (_D.SYSTEM, _T.ANY),
    "sources": (_D.RECORDS, _T.APP),
    "source_health": (_D.EPHEMERAL, _T.ATTENTION),
    "owl_freshness": (_D.WORKING_SET, _T.APP),
    "sessions": (_D.EPHEMERAL, _T.ATTENTION),
    "events": (_D.EPHEMERAL, _T.ATTENTION),
    "guidance_deliveries": (_D.EPHEMERAL, _T.ATTENTION),
    "cards": (_D.RECORDS, _T.MEMORY),
    "actions": (_D.RECORDS, _T.MEMORY),
    "card_links": (_D.RECORDS, _T.MEMORY),
    "notes": (_D.WORKING_SET, _T.MEMORY),
    "evidence": (_D.EVIDENCE, _T.MEMORY),
    "evidence_refs": (_D.EVIDENCE, _T.MEMORY),
    "artifacts": (_D.WORKING_SET, _T.MEMORY),
    "artifact_owners": (_D.WORKING_SET, _T.MEMORY),
    "imported_context": (_D.RECORDS, _T.MEMORY),
    "imported_items": (_D.RECORDS, _T.MEMORY),
    "complex_cards": (_D.RECORDS, _T.MEMORY),
    "refs": (_D.WORKING_SET, _T.MEMORY),
    "leases": (_D.EPHEMERAL, _T.MEMORY),
    "cursors": (_D.EPHEMERAL, _T.MEMORY),
    "quarantine": (_D.SYSTEM, _T.MEMORY),
    "grants": (_D.RECORDS, _T.WRITES),
    "known_recipients": (_D.RECORDS, _T.WRITES),
    "operations": (_D.RECORDS, _T.WRITES),
    "rehearsal_writes": (_D.EPHEMERAL, _T.WRITES),  # unused; migration 0310 still makes it
    "audit_log": (_D.SYSTEM, _T.WRITES),
    "tool_calls": (_D.SYSTEM, _T.WRITES),
    "mail_watermarks": (_D.RECORDS, _T.ATTENTION),
    "mail_seen": (_D.RECORDS, _T.ATTENTION),
    "mail_sync": (_D.RECORDS, _T.ATTENTION),
    "mail_sync_folders": (_D.RECORDS, _T.ATTENTION),
    "schedules": (_D.RECORDS, _T.RUNS),
    "runs": (_D.RECORDS, _T.RUNS),
    "pass_dispatches": (_D.RECORDS, _T.RUNS),
    "user_notes": (_D.EPHEMERAL, _T.RUNS),  # unused; owner notes went to chat (Q5)
    "run_reports": (_D.RECORDS, _T.RUNS),
    "report_updates": (_D.RECORDS, _T.RUNS),
    "report_review_offers": (_D.EPHEMERAL, _T.RUNS),
    "local_events": (_D.RECORDS, _T.RUNS),
    "event_labels": (_D.RECORDS, _T.MEMORY),
    "event_pairs": (_D.RECORDS, _T.MEMORY),
    "facts": (_D.RECORDS, _T.MEMORY),
    "improv_patterns": (_D.RECORDS, _T.REVIEW),
    "improv_files": (_D.EPHEMERAL, _T.REVIEW),
    "review_rounds": (_D.RECORDS, _T.REVIEW),
    "review_findings": (_D.RECORDS, _T.REVIEW),
}

TABLE_CLASSES: dict[str, DataClass] = {name: pair[0] for name, pair in TABLES.items()}
TABLE_WRITERS: dict[str, Track] = {name: pair[1] for name, pair in TABLES.items()}

LAST_TICK_KEY = "attention.last_tick_at"
"""When the tick last ran."""
GRANT_TIDY_KEY = "attention.grant_tidy_at"
"""When permissions were last offered for tidying."""
LAST_SWEEP_KEY = "memory.last_sweep_at"
"""When the sweeper last finished."""
LAST_BACKUP_KEY = "memory.last_backup_at"
"""When the database was last backed up."""
LAST_ORPHAN_SCAN_KEY = "memory.last_orphan_scan_at"
"""When the data root was last scanned for strays; dates the held orphans."""
QUARANTINE_TOLD_KEY = "memory.quarantine_told_through"
"""The `found_at` of the newest quarantined item the agent has been told about."""
PENDING_DELETIONS_KEY = "memory.pending_deletions"
"""How many deletions failed in the last sweep and wait for a retry."""
METRICS_HISTORY_KEY = "memory.metrics_history"
"""Weekly size snapshots, as JSON."""
UPDATE_CHECKED_KEY = "runs.update_checked_at"
"""When releases were last looked up."""
READ_STATE_KEY = "app.read_state"
"""The profile's `read_state` options, mirrored at every start (docs/configuration.md)."""
DELIVERY_CHECK_KEY = "attention.delivery_check"
"""JSON map of source to its fallback delivery-check record (one key: the key set is closed)."""
MAIL_SYNC_KEY = "app.mail_sync"
"""The profile's `mail_sync` (how fresh folders must be, the sync time limit), mirrored at start."""
CHAT_DAYS_KEY = "chat.days"
"""Local dates and the Codex chats that Chamberlain uses for them."""
CLAUDE_DAYS_KEY = "chat.claude_days"
"""Local dates and the Claude sessions that Chamberlain uses for them (`tick.agent: claude`)."""
CHAT_RETENTION_SCAN_KEY = "chat.retention_scan"
"""The profile zone and local day of the last bounded day-chat discovery."""
DISPATCH_PROBLEM_KEY = "runs.dispatch_problem"
"""The current scheduled dispatch failure, for the chat and Schedule views."""
OVER_BUDGET_KEY = "memory.over_budget"
"""What is over its storage budget, as `memory/repo.py` writes it."""
UPKEEP_KEY = "memory.upkeep_line"
UPDATE_TAG_KEY = "runs.update_tag"
"""The newest release found, or empty."""
REVIEW_SCAN_KEY = "review.last_scan_at"
CLEANUP_RUN_KEY = "cleanup.last_run_at"
CLEANUP_CARD_KEY = "cleanup.card"


SYSTEM_KEYS: frozenset[str] = frozenset(
    {
        LAST_TICK_KEY,
        "attention.last_wake_at",
        GRANT_TIDY_KEY,
        LAST_SWEEP_KEY,
        LAST_BACKUP_KEY,
        LAST_ORPHAN_SCAN_KEY,
        QUARANTINE_TOLD_KEY,
        PENDING_DELETIONS_KEY,
        OVER_BUDGET_KEY,
        METRICS_HISTORY_KEY,
        "app.installed_version",
        MAIL_SYNC_KEY,
        READ_STATE_KEY,
        "importer.last_import",
        UPDATE_TAG_KEY,
        UPDATE_CHECKED_KEY,
        DISPATCH_PROBLEM_KEY,
        UPKEEP_KEY,
        REVIEW_SCAN_KEY,
        CLEANUP_RUN_KEY,
        CLEANUP_CARD_KEY,
        DELIVERY_CHECK_KEY,
        CHAT_DAYS_KEY,
        CLAUDE_DAYS_KEY,
        CHAT_RETENTION_SCAN_KEY,
    }
)
"""The closed key set of `system_state` (M-2). Prefix is the writing track."""


def get_state(connection: sqlite3.Connection, key: str) -> str | None:
    _check_key(key)
    row = connection.execute("SELECT value FROM system_state WHERE key = ?", (key,)).fetchone()
    return None if row is None else str(row["value"])


def set_state(connection: sqlite3.Connection, clock: Clock, key: str, value: str) -> None:
    _check_key(key)
    connection.execute(
        "INSERT INTO system_state (key, value, updated_at) VALUES (?, ?, ?) "
        "ON CONFLICT (key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at",
        (key, value, stamp(clock)),
    )


def _check_key(key: str) -> None:
    if key not in SYSTEM_KEYS:
        raise KeyError(f"{key!r} is not a system_state key; add it to SYSTEM_KEYS (M-2)")
