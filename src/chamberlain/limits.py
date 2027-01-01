"""Every shared number, defined once.

Changing a value here changes behaviour; update the tests that prove it in the same change.
"""

from typing import Final

# --- Principle 1: attention -------------------
TOOL_COUNT: Final = 12
STANDING_PROMPT_MAX: Final = 400
TOOL_DESCRIPTION_MAX: Final = 200
RULE_MAX_CHARS: Final = 600
GUIDANCE_TOTAL_CHARS: Final = 12_000
GUIDANCE_REPLY_CHARS: Final = 800
GUIDANCE_POINTER_COST: Final = 60
GUIDANCE_POINTERS_MAX: Final = 3
NOTICES_MAX: Final = 3
NEXT_STEPS_MAX: Final = 3
NOTICE_PRIORITY: Final = 80
START_WORK_ITEMS: Final = 5
CARD_LINK_LABEL_MAX: Final = 100
"""A linked item on an open card is one line of at most this many characters."""
OPEN_CARD_GOAL_CHARS: Final = 50
OPEN_CARD_TITLE_CHARS: Final = 60
OPEN_CARD_RECOGNISE_CHARS: Final = 100
"""The triage index shows each open card on one short line; `open` has the whole card."""
NEXT_WORK_ITEMS_MAX: Final = 10
TICK_MIN_INTERVAL_SECONDS: Final = 60
SESSION_IDLE_HOURS: Final = 4

# --- Envelope ---------------------------------------
MAX_REPLY_CHARS: Final = 6_000
PAGE_CHARS: Final = 4_000
DIGEST_MAX_CHARS: Final = 1_800
"""The pass digest `next` gives when the report stage begins."""
SUMMARY_MAX: Final = 160
STAGE_NOTE_MAX: Final = 400
"""What `next` says about a stage: what to do next."""
NOTICE_DETAIL_MAX: Final = 1_500
"""A harness notice's `detail` (E-6): the quarantine notice names what moved and what to do."""
WHY_MAX: Final = 120
FIX_MAX: Final = 240
HIT_LINE_MAX: Final = 200
FIND_LIMIT_MAX: Final = 25

# --- Principle 2: memory -------------------------------------
CARD_TITLE_MAX: Final = 120
CARD_GOAL_MAX: Final = 400
CARD_POSITION_MAX: Final = 1_500
CARD_RULES_MAX: Final = 600
CARD_RECOGNISE_MAX: Final = 200
CARD_MAX_CHARS: Final = 3_000
COMPLEX_POSITION_MAX: Final = 4_000
COMPLEX_CARD_MAX_CHARS: Final = 6_000
COMPLEX_DECLINE_DAYS: Final = 30
"""After the owner declines a larger limit, the agent may not ask again for that card this long."""
COMPLEX_REASON_MAX: Final = 240
IMPORTED_CONTEXT_DAYS: Final = 60
"""Context carried over from the old harness expires on its own after this many days."""
CARD_OPEN_ACTIONS_MAX: Final = 7
ACTION_CHECK_DAYS: Final = 3
"""An action of the agent's own with no date comes back after this many days: nothing goes quiet."""
CARD_MILESTONE_ACTIONS_MAX: Final = 20
"""Open important (appointment milestone) actions on one card, counted apart from the 7."""
ACTION_TITLE_MAX: Final = 160
NOTE_MAX: Final = 1_000
NOTES_PER_ACTION_MAX: Final = 5
EVIDENCE_MAX: Final = 2_000
EVIDENCE_PER_OPEN_CARD_TARGET: Final = 15
OUTCOME_MAX: Final = 240
MAIL_BODY_MAX: Final = 200_000
REASON_MAX: Final = 240
FACT_SUBJECT_MAX: Final = 80
FACT_FIELD_MAX: Final = 60
FACT_VALUE_MAX: Final = 400
FACTS_MAX: Final = 300
"""Lasting facts on file (M-43). A new one past this is refused until the agent forgets another."""
FACT_LINE_MAX: Final = FACT_SUBJECT_MAX + FACT_FIELD_MAX + FACT_VALUE_MAX + 5
"""One `find` line of a fact, `subject | field: value`, never cut short (T-8 cuts others at 200)."""
FACT_SUBJECTS_LINE_MAX: Final = 400
"""The `start` line naming how many facts are on file and about whom."""

ATTACHMENT_TEXT_MAX_BYTES: Final = 10 * 1024 * 1024
"""The largest attachment `open` will read for text; bigger ones can be leased as a file."""
ATTACHMENT_TEXT_MAX_PAGES: Final = 100
"""PDF pages read for text. A longer file is cut short and says so."""
ATTACHMENT_TEXT_MAX_CHARS: Final = 400_000
"""Characters of extracted text kept per attachment; the rest is cut and the reply says so."""
VIEWER_ATTACHMENT_MAX_BYTES: Final = 10 * 1024 * 1024
"""The largest attachment the viewer opens; it travels as base64 inside one JSON reply."""
VIEWER_MESSAGE_MAX_CHARS: Final = 400_000
"""Characters of a message body the viewer shows; the rest is cut and the page says so."""
ARTIFACT_DEFAULT_DAYS: Final = 30
ARTIFACT_MAX_DAYS: Final = 180
SESSION_ARTIFACT_HOURS: Final = 24
IMPORT_MAX_BYTES: Final = 25 * 1024 * 1024
CARD_ARTIFACT_BYTES: Final = 20 * 1024 * 1024
TOTAL_ARTIFACT_BYTES: Final = 500 * 1024 * 1024
VIEWER_DISK_CACHE_BYTES: Final = 16 * 1024 * 1024
VIEWER_PROFILE_MAX_BYTES: Final = 300 * 1024 * 1024
LEASE_MINUTES: Final = 30
CURSOR_HOURS: Final = 2
REF_DAYS: Final = 30
NOTE_IDLE_DAYS: Final = 30
QUARANTINE_DAYS: Final = 14
CARD_OUTCOME_DAYS: Final = 365
ACTION_OUTCOME_DAYS: Final = 90
UNCERTAIN_ABANDON_DAYS: Final = 14
"""An uncertain operation nothing can resend is closed unsettled after this many days.
Never applies to a send the harness holds the text of (W-40)."""
UNCERTAIN_SEND_RECHECK_HOURS: Final = 24
"""An uncertain mail send is looked for once more after this long (W-37)."""
OPERATION_OWNER_GRACE_HOURS: Final = 24
AUDIT_DAYS: Final = 730
"""Audit rows, finished operations and ended grants nobody refers to are deleted this long
after they ended. An operation must outlive any repeat of it: the attempt number it adds to
keeps a repeat's Message-ID and calendar UID new, so reconcile never finds an old send."""
BACKUP_DAILY_SLOTS: Final = 2
BACKUP_WEEKLY_SLOTS: Final = 2
LOG_DAYS: Final = 14
LOG_MAX_BYTES: Final = 20 * 1024 * 1024
EXPORT_DAYS: Final = 7
"""Exports (`exports/`, owner utilities) are deleted by the sweeper after this many days."""
EXPORT_MAX_BYTES: Final = 200 * 1024 * 1024
"""The attachments one export may hold."""

# --- Writes and grants -------------------------
SETTLE_AFTER_MINUTES: Final = 10
CONNECTOR_DEADLINE_SECONDS: Final = 30
"""Every call to a calendar server gives up after this long (P-17). Thunderbird's bridge has its
own, longer deadlines; `SETTLE_AFTER_MINUTES` and the margin below outlast those too."""
ABSENCE_MARGIN_SECONDS: Final = 120
"""Safety margin after the deadline: a timed-out write may land late (W-12)."""
REPEAT_WINDOW_HOURS: Final = 24
SENDS_PER_HOUR: Final = 200
"""Sends per mailbox per hour (owner, 2026-11-25: 20 was too low). Mail only to the owner's
own addresses is not capped, so a live test never hits it."""
MARK_READ_MAX: Final = 200
MOVE_BATCH_MAX: Final = 500
"""Messages one `mail.move` or `mail.trash` write moves together (one client call, one check)."""
ONE_OFF_GRANT_DAYS: Final = 7
OUTSIDE_PROMPT_MAX: Final = 2_000
GRANT_TIDY_DAYS: Final = 21
PROPOSAL_LAPSE_DAYS: Final = 7

# --- Recurring events ------------------------------
RECURRENCE_INTERVAL_MAX: Final = 99
RECURRENCE_COUNT_MAX: Final = 1_000
RECURRENCE_ZONE_MAX: Final = 64
RECURRENCE_EXPAND_MAX: Final = 500
"""Most occurrences one window read may expand from a single series."""

FIND_MAIL_DAYS: Final = 90
"""A mail `find` without `since` searches this many days back. Thunderbird lists a folder oldest
first and the add-on scans at most a bounded number of messages, so an unbounded search of a
large mailbox missed recent mail or timed out (found live, 2026-11-25)."""

GRANT_TITLE_MAX: Final = 80
GRANT_SUMMARY_MAX: Final = 300

# --- Pages of remote lists ---------------------
MAIL_PAGE_MAX: Final = 200
CALENDAR_PAGE_MAX: Final = 250

# --- The profile's schedule and mail sync ------
SCHEDULE_NAME_PATTERN: Final = r"^[a-z0-9_.-]{1,40}$"
CLOCK_TIME_PATTERN: Final = r"^([01][0-9]|2[0-3]):[0-5][0-9]$"
PRESYNC_MINUTES: Final = 5
"""Default lead of the mail folder sync before a scheduled pass."""
PRESYNC_MAX_MINUTES: Final = 120
TICK_MINUTES: Final = 60
"""Default time between two ticks."""
TICK_MAX_MINUTES: Final = 1440
MAIL_FRESH_MINUTES: Final = 10
"""A folder synced longer ago than this is synced again before the scan or the agent reads it
(A-24)."""
MAIL_SYNC_SECONDS: Final = 300
"""The whole sync of one source gives up after this long and goes on with the folders that
finished (A-25). Normal syncs end far sooner, so this only bounds a stuck folder."""
DELIVERY_CHECK_SECONDS: Final = 300
"""How long the delivery check waits for its message to arrive."""
