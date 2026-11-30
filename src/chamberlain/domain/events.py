"""Event kinds and states.

Contract: docs/contracts/07-attention.md (Events).
"""

from enum import StrEnum


class EventKind(StrEnum):
    MAIL_NEW_UNMATCHED = "mail.new_unmatched"
    ACTION_DUE = "action.due"
    REMINDER_DUE = "reminder.due"
    CARD_REVIEW_DUE = "card.review_due"
    CARD_ROTATION_DUE = "card.rotation_due"
    GRANT_NEEDED = "grant.needed"
    GRANT_TIDY_DUE = "grant.tidy_due"
    GRANT_REVIEW_DUE = "grant.review_due"
    OPERATION_UNCERTAIN = "operation.uncertain"
    SEND_MISSING = "send.missing"
    SOURCE_STALE = "source.stale"
    SOURCE_SIGN_IN_NEEDED = "source.sign_in_needed"
    CALENDAR_CONFLICT = "calendar.conflict"
    CALENDAR_LABEL_NEEDED = "calendar.label_needed"
    USER_NOTE = "user.note"
    OWNER_ACTION_ANSWERED = "owner.action_answered"
    STORAGE_OVER_BUDGET = "storage.over_budget"
    STORAGE_ORPHANS = "storage.orphans"
    UPDATE_AVAILABLE = "update.available"
    SCHEDULE_PASS_DUE = "schedule.pass_due"
    REPORT_DUE = "report.due"
    HARNESS_REVIEW = "harness.review"


class EventState(StrEnum):
    NEW = "new"
    DELIVERED = "delivered"
    HANDLED = "handled"
    EXPIRED = "expired"


NOT_AGENT_HANDLEABLE = frozenset({EventKind.SOURCE_SIGN_IN_NEEDED})
"""Events that close only when the condition ends (A-4)."""
