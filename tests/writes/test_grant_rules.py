"""Pure grant rules: what a standing scope covers, matched on exact fields."""

import pytest
from pydantic import ValidationError

from chamberlain.domain.grants import StandingScope
from chamberlain.domain.intents import (
    CalendarDelete,
    IntentKind,
    MailMarkRead,
    MailMove,
    MailSend,
    MailTrash,
)
from chamberlain.limits import SENDS_PER_HOUR
from chamberlain.safety.policy import scope_mismatch
from chamberlain.schema.errors import ChamberlainError, ErrorCode
from chamberlain.writes.models import WritePolicy
from support.write_rig import CALENDAR, MAIL, WriteRig

SEND = MailSend(source=MAIL, to=("friend@example.org",), subject="s", body="b")


def test_g12_config_may_tighten_the_send_cap_but_never_loosen_it() -> None:
    for bad in (
        {"zone": "Mars/Base"},
        {"sends_per_hour": SENDS_PER_HOUR + 1},
        {"sends_per_hour": 0},
    ):
        with pytest.raises(ChamberlainError) as raised:
            WritePolicy(**bad)  # type: ignore[arg-type]
        assert raised.value.code is ErrorCode.CONFIG_INVALID


def test_g1_a_standing_send_scope_names_recipients_and_a_daily_limit() -> None:
    kinds = frozenset({IntentKind.MAIL_SEND})
    with pytest.raises(ValidationError):
        StandingScope(source=MAIL, intent_kinds=kinds, title="t", max_per_day=3)
    with pytest.raises(ValidationError):
        StandingScope(source=MAIL, intent_kinds=kinds, title="t", recipients=frozenset({"a@b.co"}))
    with pytest.raises(ValidationError):
        StandingScope(source=MAIL, intent_kinds=frozenset(), title="t")


# --- W-22: exact-field scope matching -----------------------------------------------------


def scope(**kwargs: object) -> StandingScope:
    base: dict[str, object] = {
        "source": MAIL,
        "intent_kinds": frozenset({IntentKind.MAIL_SEND}),
        "title": "t",
        "recipients": frozenset({"friend@example.org"}),
        "max_per_day": 3,
    }
    return StandingScope.model_validate({**base, **kwargs})


def test_w22_matching_is_exact_never_fuzzy() -> None:
    assert not scope_mismatch(scope(), SEND, None)
    other = SEND.model_copy(update={"to": ("friend@example.org.evil.test",)})
    assert scope_mismatch(scope(), other, None)
    assert scope_mismatch(scope(recipients=frozenset({"friend@example.org"})), other, None)
    sub = SEND.model_copy(update={"to": ("a@mail.example.org",)})
    domain = scope(recipients=frozenset(), recipient_domains=frozenset({"example.org"}))
    assert scope_mismatch(domain, sub, None)
    same = SEND.model_copy(update={"to": ("a@example.org",)})
    assert not scope_mismatch(domain, same, None)
    assert scope_mismatch(scope(), SEND.model_copy(update={"cc": ("x@example.org",)}), None)
    assert scope_mismatch(scope(), SEND.model_copy(update={"source": "mail:other"}), None)


def test_w22_kind_card_folder_and_read_state_are_each_exact() -> None:
    assert scope_mismatch(scope(intent_kinds=frozenset({IntentKind.MAIL_DRAFT_SAVE})), SEND, None)
    assert scope_mismatch(scope(card="card_0123456789abcdef"), SEND, None)
    assert not scope_mismatch(scope(card="card_0123456789abcdef"), SEND, "card_0123456789abcdef")
    move = MailMove(source=MAIL, messages=("msg_0123456789abcdef",), to_folder="f-archive")
    mover = scope(intent_kinds=frozenset({IntentKind.MAIL_MOVE}), recipients=frozenset())
    assert scope_mismatch(mover, move, None)
    filing = scope(
        intent_kinds=frozenset({IntentKind.MAIL_MOVE}),
        recipients=frozenset(),
        folders=frozenset({"f-archive"}),
    )
    assert not scope_mismatch(filing, move, None)
    reading = move.model_copy(update={"mark_read": True})
    assert scope_mismatch(filing, reading, None)
    allowed = filing.model_copy(update={"allow_mark_read": True})
    assert not scope_mismatch(allowed, reading, None)
    trash = MailTrash(source=MAIL, messages=("msg_0123456789abcdef",), from_folder="f-inbox")
    trashing = scope(
        intent_kinds=frozenset({IntentKind.MAIL_TRASH}),
        recipients=frozenset(),
        folders=frozenset({"f-inbox"}),
    )
    assert not scope_mismatch(trashing, trash, None)
    assert scope_mismatch(trashing, trash.model_copy(update={"from_folder": "f-x"}), None)
    mark = MailMarkRead(source=MAIL, messages=("msg_0123456789abcdef",))
    marker = scope(intent_kinds=frozenset({IntentKind.MAIL_MARK_READ}), recipients=frozenset())
    assert scope_mismatch(marker, mark, None)
    assert not scope_mismatch(marker.model_copy(update={"allow_mark_read": True}), mark, None)


def test_w22_a_standing_scope_never_covers_a_calendar_update_it_cannot_see(rig: WriteRig) -> None:

    delete = CalendarDelete(source=CALENDAR, event_ref="cev_0123456789abcdef", expected_etag='"e1"')
    broad = scope(
        source=CALENDAR,
        intent_kinds=frozenset({IntentKind.CALENDAR_DELETE}),
        recipients=frozenset(),
    )
    assert scope_mismatch(broad, delete, None)
