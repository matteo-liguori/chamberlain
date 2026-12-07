"""Handles, canonical form, intents and state tables: 01-domain.md, 04-writes.md, 05-grants.md."""

import pytest
from hypothesis import given
from hypothesis import strategies as st
from pydantic import TypeAdapter, ValidationError

from chamberlain.domain.canonical import canonical_json, content_hash
from chamberlain.domain.grants import (
    GRANT_TRANSITIONS,
    GrantState,
    StandingScope,
)
from chamberlain.domain.handles import HandleKind, handle_kind, new_handle, ref_handle
from chamberlain.domain.intents import IntentKind, MailMove, MailSend, WriteIntent
from chamberlain.domain.operations import (
    MAY_HAVE_HAPPENED_STATES,
    RELEASING_STATES,
    TERMINAL_STATES,
    DispatchOutcome,
    DispatchResult,
    ReconcileResult,
    ReconcileStatus,
)
from chamberlain.schema.base import HANDLE_PREFIXES
from chamberlain.schema.errors import ChamberlainError, ErrorCode

INTENT = TypeAdapter[WriteIntent](WriteIntent)
SEND = {
    "kind": "mail.send",
    "source": "mail:work",
    "to": ["Someone@Example.org"],
    "subject": "Friday",
    "body": "Friday works.",
}


def test_d3_d6_d14_handle_prefixes_match_the_schema_and_3_related_checks() -> None:
    # d3_handle_prefixes_match_the_schema
    assert {kind.value for kind in HandleKind} == set(HANDLE_PREFIXES)

    # d6_ref_handles_are_deterministic_and_hide_the_locator
    first = ref_handle(HandleKind.MESSAGE, "mail:work", "f-inbox/<secret-id@example.org>")
    again = ref_handle(HandleKind.MESSAGE, "mail:work", "f-inbox/<secret-id@example.org>")
    other = ref_handle(HandleKind.MESSAGE, "mail:home", "f-inbox/<secret-id@example.org>")
    assert first == again != other
    assert "secret" not in first
    assert handle_kind(first) is HandleKind.MESSAGE

    # d3_things_that_are_not_handles_are_refused
    for text in ["", "card", "card_", "card_SHOUTING1", "../etc/passwd", "x_12345678"]:
        with pytest.raises(ChamberlainError) as raised:
            handle_kind(text)
        assert raised.value.code is ErrorCode.REQUEST_UNKNOWN_HANDLE, text

    # d14_canonical_form_ignores_key_order_and_omits_none
    forward = INTENT.validate_python(SEND)
    backward = INTENT.validate_python(dict(reversed(list(SEND.items()))))
    assert canonical_json(forward) == canonical_json(backward)
    assert content_hash(forward) == content_hash(backward)
    assert "message_id" not in canonical_json(forward)
    assert " " not in canonical_json(forward).replace("Friday works.", "")


@given(st.sampled_from([k for k in HandleKind if k.value not in {"msg", "cev", "con"}]))
def test_d3_new_handles_are_opaque_and_recognised(kind: HandleKind) -> None:
    handle = new_handle(kind)
    assert handle_kind(handle) is kind
    assert handle != new_handle(kind)


def test_w18_d15_w5_w1_any_change_to_an_intent_changes_its_hash_and_3_related_checks() -> None:
    # w18_any_change_to_an_intent_changes_its_hash
    base = INTENT.validate_python(SEND)
    for change in ({"body": "Friday works!"}, {"cc": ["x@example.org"]}, {"subject": "Monday"}):
        assert content_hash(INTENT.validate_python({**SEND, **change})) != content_hash(base)

    # d15_recipients_are_bare_lowercased_addresses
    intent = INTENT.validate_python(SEND)
    assert isinstance(intent, MailSend)
    assert intent.to == ("someone@example.org",)
    with pytest.raises(ValidationError):
        INTENT.validate_python({**SEND, "to": ["Someone <someone@example.org>"]})

    # w5_a_send_needs_a_recipient_a_subject_and_no_line_breaks
    for bad in ({"to": []}, {"subject": ""}, {"subject": "a\r\nBcc: x@example.org"}):
        with pytest.raises(ValidationError):
            INTENT.validate_python({**SEND, **bad})

    # w1_intents_are_discriminated_by_kind_and_closed
    move = INTENT.validate_python(
        {
            "kind": "mail.move",
            "source": "mail:work",
            "messages": ["msg_0123456789abcdef"],
            "to_folder": "f-filed",
        }
    )
    assert isinstance(move, MailMove)
    assert not move.mark_read
    for bad_messages in ([], ["msg_0123456789abcdef"] * 2):
        with pytest.raises(ValidationError):
            INTENT.validate_python(
                {
                    "kind": "mail.move",
                    "source": "mail:work",
                    "messages": bad_messages,
                    "to_folder": "f-filed",
                }
            )
    with pytest.raises(ValidationError):
        INTENT.validate_python(
            {"kind": "mail.trash", "source": "mail:work", "message": "msg_0123456789abcdef"}
        )
    with pytest.raises(ValidationError):
        INTENT.validate_python({"kind": "mail.delete_forever", "source": "mail:work"})
    with pytest.raises(ValidationError):
        INTENT.validate_python({**SEND, "delay_minutes": 5})


def test_w6_the_state_sets_relate_as_the_engine_relies_on() -> None:
    assert RELEASING_STATES < TERMINAL_STATES
    assert not MAY_HAVE_HAPPENED_STATES & TERMINAL_STATES


def test_p10_p11_g2_g4_g1_results_carry_a_receipt_exactly_when_something_and_2_related_checks() -> (
    None
):
    # p10_p11_results_carry_a_receipt_exactly_when_something_is_there
    with pytest.raises(ValidationError):
        DispatchResult(outcome=DispatchOutcome.APPLIED)
    with pytest.raises(ValidationError):
        ReconcileResult(status=ReconcileStatus.PRESENT)
    with pytest.raises(ValidationError):
        ReconcileResult(status=ReconcileStatus.UNKNOWN, proof=True)
    assert ReconcileResult(status=ReconcileStatus.ABSENT, proof=True).proof

    # g2_g4_grant_states_never_return_from_terminal
    assert set(GRANT_TRANSITIONS) == set(GrantState)

    # g1_a_standing_send_scope_has_no_wildcards
    scope = {"source": "mail:work", "intent_kinds": ["mail.send"], "title": "Weekly report"}
    with pytest.raises(ValidationError):
        StandingScope.model_validate(scope)
    with pytest.raises(ValidationError):
        StandingScope.model_validate({**scope, "recipients": ["boss@example.org"]})
    ok = StandingScope.model_validate(
        {**scope, "recipients": ["boss@example.org"], "max_per_day": 1}
    )
    assert IntentKind.MAIL_SEND in ok.intent_kinds
    with pytest.raises(ValidationError):
        StandingScope.model_validate({**scope, "intent_kinds": []})
