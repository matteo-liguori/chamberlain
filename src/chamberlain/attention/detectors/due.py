"""Due work: actions, snoozed actions coming back, cards due for upkeep.

Contract: docs/contracts/07-attention.md. Summaries name handles only (E-8).
"""

from collections.abc import Iterable
from datetime import datetime

from chamberlain.attention.models import DetectorInput, EventAttrs, EventDraft, draft
from chamberlain.domain.events import EventKind


def _at(stamp: str | None) -> datetime | None:
    return None if stamp is None else datetime.fromisoformat(stamp)


def action_due(data: DetectorInput) -> Iterable[EventDraft]:
    """An open action past its due time that is not snoozed (A-2: snoozed is silent)."""
    for action in data.actions:
        due, snooze = _at(action.due_at), _at(action.snooze_until)
        if (
            not action.important
            and due is not None
            and due <= data.now
            and (snooze is None or snooze <= data.now)
        ):
            yield draft(
                EventKind.ACTION_DUE,
                action.handle,
                f"Action {action.handle} on card {action.card} is due.",
                EventAttrs(card=action.card),
            )


def reminder_due(data: DetectorInput) -> Iterable[EventDraft]:
    """Snoozed work that has come back, including reminders before an appointment starts."""
    for action in data.actions:
        due, snooze = _at(action.due_at), _at(action.snooze_until)
        back = snooze is not None and snooze <= data.now
        if action.important:
            if due is not None and data.now < due and (snooze is None or back):
                yield draft(
                    EventKind.REMINDER_DUE,
                    action.handle,
                    f"Important appointment reminder {action.handle} on card {action.card} "
                    "is waiting for the owner's acknowledgement.",
                    EventAttrs(card=action.card, reason="appointment"),
                )
        elif back and (due is None or data.now < due):
            yield draft(
                EventKind.REMINDER_DUE,
                action.handle,
                f"Action {action.handle} on card {action.card} is back from its snooze.",
                EventAttrs(card=action.card),
            )


def card_review_due(data: DetectorInput) -> Iterable[EventDraft]:
    yield from _complex_decided(data)
    for card in data.cards:
        if card.over_cap:
            yield draft(
                EventKind.CARD_REVIEW_DUE,
                card.handle,
                f"Card {card.handle} is over its size cap and needs trimming.",
                EventAttrs(card=card.handle, reason="over_cap"),
                bump=5,
            )
            continue
        if card.has_context:
            # A card holding notes from the old system is not judged for closing: the agent
            # first folds the notes into it (rule card.context, shown when it opens the card).
            yield draft(
                EventKind.CARD_REVIEW_DUE,
                card.handle,
                f"Card {card.handle} is next in the upkeep rotation and still holds notes "
                "from the old system.",
                EventAttrs(card=card.handle, reason="context"),
            )


def card_rotation_due(data: DetectorInput) -> Iterable[EventDraft]:
    """One event for each card in the pass's rotation: the open cards checked longest ago.

    A card still holding old-system notes is raised as `card.review_due` (context) instead."""
    for card in data.rotation:
        if card.has_context:
            continue
        days = max(0, (data.now - datetime.fromisoformat(card.checked_at)).days)
        yield draft(
            EventKind.CARD_ROTATION_DUE,
            card.handle,
            f"Card {card.handle}: last checked {days} days ago, {card.mail_since} mail linked "
            f"since, {card.open_actions} open actions.",
            EventAttrs(card=card.handle),
        )


def _complex_decided(data: DetectorInput) -> Iterable[EventDraft]:
    """Tell the agent how the owner answered a request for a larger card limit (M-36)."""
    for decision in data.complex_decisions:
        if decision.state == "approved":
            summary = f"The owner approved a larger limit for card {decision.card}."
            reason = "complex_approved"
        else:
            until = (decision.blocked_until or "")[:10]
            summary = (
                f"The owner declined a larger limit for card {decision.card}; "
                f"ask again after {until}."
            )
            reason = "complex_declined"
        yield draft(
            EventKind.CARD_REVIEW_DUE,
            decision.card,
            summary,
            EventAttrs(card=decision.card, reason=reason),
            bump=3,
            discriminator=f"{reason}:{decision.decided_at}",
        )
