"""Pin the public alert names in docs/contracts/07-attention.md."""

from chamberlain.domain.events import EventKind


def test_a1_event_kinds_have_exact_public_names() -> None:
    # __members__ includes alias names. This contract currently declares no aliases.
    assert {name: kind.value for name, kind in EventKind.__members__.items()} == {
        "MAIL_NEW_UNMATCHED": "mail.new_unmatched",
        "ACTION_DUE": "action.due",
        "REMINDER_DUE": "reminder.due",
        "CARD_REVIEW_DUE": "card.review_due",
        "CARD_ROTATION_DUE": "card.rotation_due",
        "GRANT_NEEDED": "grant.needed",
        "GRANT_TIDY_DUE": "grant.tidy_due",
        "GRANT_REVIEW_DUE": "grant.review_due",
        "OPERATION_UNCERTAIN": "operation.uncertain",
        "SEND_MISSING": "send.missing",
        "SOURCE_STALE": "source.stale",
        "SOURCE_SIGN_IN_NEEDED": "source.sign_in_needed",
        "CALENDAR_CONFLICT": "calendar.conflict",
        "CALENDAR_LABEL_NEEDED": "calendar.label_needed",
        "USER_NOTE": "user.note",
        "OWNER_ACTION_ANSWERED": "owner.action_answered",
        "STORAGE_OVER_BUDGET": "storage.over_budget",
        "STORAGE_ORPHANS": "storage.orphans",
        "UPDATE_AVAILABLE": "update.available",
        "SCHEDULE_PASS_DUE": "schedule.pass_due",
        "REPORT_DUE": "report.due",
        "HARNESS_REVIEW": "harness.review",
    }
