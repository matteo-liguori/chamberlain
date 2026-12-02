"""One pure detector per event kind.

Contract: docs/contracts/07-attention.md (A-5, A-8). A detector reads; it
never writes and never calls a connector.
"""

from collections.abc import Callable, Iterable

from chamberlain.attention.detectors import calendar, due, operations, passes, sources
from chamberlain.attention.models import DetectorInput, EventDraft
from chamberlain.domain.events import EventKind

Detector = Callable[[DetectorInput], Iterable[EventDraft]]

DETECTORS: dict[EventKind, Detector] = {
    EventKind.MAIL_NEW_UNMATCHED: operations.new_unmatched,
    EventKind.ACTION_DUE: due.action_due,
    EventKind.REMINDER_DUE: due.reminder_due,
    EventKind.CARD_REVIEW_DUE: due.card_review_due,
    EventKind.CARD_ROTATION_DUE: due.card_rotation_due,
    EventKind.GRANT_NEEDED: operations.grant_needed,
    EventKind.GRANT_REVIEW_DUE: operations.grant_review_due,
    EventKind.GRANT_TIDY_DUE: operations.grant_tidy_due,
    EventKind.OPERATION_UNCERTAIN: operations.operation_uncertain,
    EventKind.SEND_MISSING: operations.send_missing,
    EventKind.SOURCE_STALE: sources.source_stale,
    EventKind.SOURCE_SIGN_IN_NEEDED: sources.source_sign_in_needed,
    EventKind.CALENDAR_CONFLICT: calendar.calendar_conflict,
    EventKind.CALENDAR_LABEL_NEEDED: calendar.calendar_label_needed,
    EventKind.USER_NOTE: passes.user_note,
    EventKind.OWNER_ACTION_ANSWERED: passes.owner_action_answered,
    EventKind.STORAGE_OVER_BUDGET: operations.over_budget,
    EventKind.STORAGE_ORPHANS: operations.orphans,
    EventKind.UPDATE_AVAILABLE: passes.update_available,
    EventKind.SCHEDULE_PASS_DUE: passes.schedule_pass_due,
    EventKind.REPORT_DUE: passes.report_due,
    EventKind.HARNESS_REVIEW: passes.harness_review,
}
"""Exactly one detector for every `EventKind` (A-5)."""
