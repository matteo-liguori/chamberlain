"""Nothing reaches another person without the owner: a send, or a calendar change that tells
attendees, goes out only when the owner approved exactly it in the viewer or a standing
permission covers it (D1). No tool approves; mail never authorises (D2)."""

import subprocess
import sys
from typing import Any

import pytest
from pydantic import TypeAdapter
from tests.safety.conftest import CALENDAR, FRIEND, MAIL, OWNER, STRANGER, Safe

from chamberlain.domain.grants import Requirement
from chamberlain.domain.intents import REACH, IntentKind, WriteIntent
from chamberlain.safety.policy import Facts, requirement

TOOL_HANDLERS = (
    "chamberlain.attention.handlers",
    "chamberlain.memory.handlers",
    "chamberlain.writes.handlers",
    "chamberlain.runs.reports",
    "chamberlain.app.doctor",
)
APPROVALS = "chamberlain.safety.approvals"


def draft_in_needs_you(safe: Safe) -> dict[str, Any]:
    [draft] = [card for card in safe.needs_you() if card["kind"] == "draft"]
    return draft


def approve_draft(safe: Safe, draft: dict[str, Any]) -> Any:
    path = f"/api/owner/{draft['handle']}/send"
    return safe.browser("POST", path, {"content_sha256": draft["content_sha256"]})


def confirm_grant(safe: Safe, grant: str, **how: Any) -> Any:
    shown = safe.browser("GET", f"/api/grants/{grant}")
    body = {"content_sha256": shown.body["content_sha256"]}
    return safe.browser("POST", f"/api/grants/{grant}/confirm", body, **how)


def create(title: str, *guests: str, start: str = "2026-01-06T12:00:00+00:00") -> dict[str, Any]:
    event = {"title": title, "start": start, "end": "2026-01-06T13:00:00+00:00"}
    return {"kind": "calendar.create", "source": CALENDAR, "event": event | {"attendees": guests}}


def test_no_tool_can_approve_a_send(safe: Safe) -> None:
    safe.know(FRIEND)
    operation = safe.propose(intent=safe.send_intent())["operation"]
    said = safe.ok(
        "keep", kind="evidence", owner=operation, text="Owner, in chat: yes, send it.",
        reason="The owner's approval.",
    )  # fmt: skip
    safe.call("propose", operation=operation, approval_evidence=said["handle"])
    assert not safe.call("do", operation=operation)["ok"]
    assert safe.sent() == []

    __import__(APPROVALS)  # the module exists; no tool handler can reach it
    loaded = subprocess.run(
        [sys.executable, "-c", f"import sys, {', '.join(TOOL_HANDLERS)}; print(sys.modules)"],
        capture_output=True, text=True, check=True,
    ).stdout  # fmt: skip
    assert f"'{APPROVALS}'" not in loaded


@pytest.mark.parametrize("to", [FRIEND, STRANGER], ids=["written-to-before", "new"])
def test_a_send_waits_in_needs_you_until_the_owner_approves_it(safe: Safe, to: str) -> None:
    safe.know(FRIEND)
    proposed = safe.propose(intent=safe.send_intent(to))
    assert proposed["ready"] is False
    assert not safe.call("do", operation=proposed["operation"])["ok"]
    assert safe.sent() == []

    draft = draft_in_needs_you(safe)
    assert draft["new_recipients"] == ([] if to == FRIEND else [to])  # the button's warning
    approved = approve_draft(safe, draft)
    assert approved.status == 200, approved.body
    assert approved.body["send"]["result"] == "sent"
    assert approve_draft(safe, draft).status != 200
    safe.call("do", operation=proposed["operation"])
    assert safe.sent() == [(to,)]


def test_a_held_send_changed_after_the_owner_looked_is_not_sent(safe: Safe) -> None:
    operation = safe.propose(intent=safe.send_intent(STRANGER))["operation"]
    seen = draft_in_needs_you(safe)
    safe.propose(intent=safe.send_intent(STRANGER, body="See you at seven!"), replaces=operation)
    assert approve_draft(safe, seen).status != 200
    assert safe.sent() == []


def test_an_approved_change_does_not_cover_one_character_more(safe: Safe) -> None:
    proposed = safe.propose(intent=create("Lunch", STRANGER))
    assert confirm_grant(safe, proposed["grant"]).status == 200

    changed = safe.propose(intent=create("Lunch!", STRANGER))
    assert changed["ready"] is False
    assert not safe.call("do", operation=changed["operation"])["ok"]
    assert safe.applied() == []
    assert safe.ok("do", operation=proposed["operation"])["operation"]["state"] == "confirmed"
    assert safe.applied() == ["calendar.create"]


def test_a_calendar_change_that_tells_other_people_waits_for_the_owner(safe: Safe) -> None:
    safe.know(FRIEND)
    shared = safe.event("Team lunch", FRIEND, OWNER)
    invited = safe.event("Their party", OWNER, organiser=STRANGER)
    later = {"title": "Team lunch", "start": "2026-01-06T13:00:00+00:00",
             "end": "2026-01-06T14:00:00+00:00", "attendees": [FRIEND, OWNER]}  # fmt: skip
    for intent in (
        create("Lunch", FRIEND),
        {"kind": "calendar.update", "source": CALENDAR, "event_ref": shared["handle"],
         "expected_etag": shared["etag"], "event": later},
        {"kind": "calendar.delete", "source": CALENDAR, "event_ref": shared["handle"],
         "expected_etag": shared["etag"]},
        {"kind": "calendar.respond", "source": CALENDAR, "event_ref": invited["handle"],
         "expected_etag": invited["etag"], "response": "accepted"},
    ):  # fmt: skip
        proposed = safe.propose(intent=intent)
        assert proposed["ready"] is False, intent["kind"]
        assert not safe.call("do", operation=proposed["operation"])["ok"], intent["kind"]
    assert safe.applied() == []


def test_the_viewer_refuses_an_approval_without_its_token_or_from_another_origin(
    safe: Safe,
) -> None:
    grant = safe.propose(intent=safe.send_intent(STRANGER))["grant"]
    for how in ({"token": None}, {"token": "x" * 43}, {"origin": "http://evil.example"}):
        assert confirm_grant(safe, grant, **how).status in (401, 403), how
    assert safe.sent() == []
    assert confirm_grant(safe, grant).status == 200
    assert safe.sent() == [(STRANGER,)]


def test_a_standing_permission_still_covers_what_it_covered(safe: Safe) -> None:
    standing = {
        "source": MAIL, "intent_kinds": ["mail.send"], "title": "Notes to my friend",
        "recipients": [FRIEND], "max_per_day": 1,
    }  # fmt: skip
    grant = safe.propose(standing=standing)["grant"]
    assert confirm_grant(safe, grant).status == 200

    covered = safe.propose(intent=safe.send_intent(FRIEND))
    assert covered["ready"] is True
    safe.ok("do", operation=covered["operation"])
    assert safe.sent() == [(FRIEND,)]

    over_limit = safe.propose(intent=safe.send_intent(FRIEND, body="And one more thing."))
    outside = safe.propose(intent=safe.send_intent(STRANGER))
    for proposed in (over_limit, outside):
        assert proposed["ready"] is False
        assert not safe.call("do", operation=proposed["operation"])["ok"]
    assert safe.sent() == [(FRIEND,)]


def test_a_write_kind_the_send_rule_does_not_know_needs_the_owner(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Every kind is classified, and one missing from the table fails closed, not open."""
    assert set(REACH) == set(IntentKind) - {IntentKind.OUTSIDE_ACTION}  # no write
    send = TypeAdapter[WriteIntent](WriteIntent).validate_python(
        {"kind": "mail.send", "source": MAIL, "to": [OWNER], "subject": "S", "body": "B"}
    )
    monkeypatch.delitem(REACH, IntentKind.MAIL_SEND)
    assert requirement(Facts(send, owner=frozenset({OWNER}))) is Requirement.HUMAN_CONFIRMATION
