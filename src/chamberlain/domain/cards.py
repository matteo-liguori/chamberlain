"""Card and note rules that need no storage: sizes and the owner kinds of evidence."""

from datetime import datetime
from enum import StrEnum

from chamberlain.limits import CARD_MAX_CHARS
from chamberlain.schema.tools import CardView


class EvidenceOwnerKind(StrEnum):
    CARD = "card"
    ACTION = "action"
    GRANT = "grant"
    OPERATION = "operation"


EVIDENCE_OWNER_PREFIX: dict[EvidenceOwnerKind, str] = {
    EvidenceOwnerKind.CARD: "card",
    EvidenceOwnerKind.ACTION: "act",
    EvidenceOwnerKind.GRANT: "grant",
    EvidenceOwnerKind.OPERATION: "op",
}


def evidence_owner_kind(handle: str) -> EvidenceOwnerKind | None:
    """The evidence owner kind a handle names, or None (T-10)."""
    prefix = handle.partition("_")[0]
    for kind, known in EVIDENCE_OWNER_PREFIX.items():
        if known == prefix:
            return kind
    return None


def awake[T: (str, datetime)](snooze_until: T | None, now: T) -> bool:
    """An action that is not snoozed now: never was, or the time is up."""
    return snooze_until is None or snooze_until <= now


def overdue[T: (str, datetime)](due_at: T | None, snooze_until: T | None, now: T) -> bool:
    """Past its due time and not snoozed. An important date has reminders instead."""
    return due_at is not None and due_at <= now and awake(snooze_until, now)


def card_size(card: CardView) -> int:
    """Characters of the serialised card with its open actions (M-12)."""
    # Cards without a hint retain the size they had before the field was added.
    excluded = _NOT_COUNTED if card.recognise else _NOT_COUNTED | {"recognise"}
    return len(card.model_dump_json(exclude_none=True, exclude=excluded))


_NOT_COUNTED = {"context", "complex"}
"""Fields that describe the card's surroundings; they never count against its size."""


def card_over_cap(card: CardView, limit: int = CARD_MAX_CHARS) -> bool:
    return card_size(card) > limit
