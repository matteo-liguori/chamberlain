"""The owner's sending rules arrive only when sending; start names the facts on file."""

import json
from typing import Any

from tests.integration.conftest import MAIL, Stack

SEND_TEXT = "Sign every outgoing note with the first name only."


def _owner_file(stack: Stack, topics: dict[str, str]) -> None:
    private = stack.root / "config" / "owner-instructions.yaml"
    private.parent.mkdir(parents=True, exist_ok=True)
    private.write_bytes(json.dumps({"topics": topics}).encode())


def _ids(reply: dict[str, Any]) -> list[str]:
    return [g["id"] for g in reply.get("guidance", [])]


def test_the_send_group_rides_on_an_outgoing_proposal_and_not_on_a_move_or_mark_read(
    stack: Stack,
) -> None:
    _owner_file(stack, {"Sending rules": SEND_TEXT})
    stack.fake.mail.add_message(MAIL, internet_message_id="<one@example.org>")
    stack.start()
    stack.know("friend@example.org")
    message = stack.ok("find", scope="mail", source=MAIL)["hits"][0]["handle"]

    marked = stack.call(
        "propose", intent={"kind": "mail.mark_read", "source": MAIL, "messages": [message]}
    )
    assert "owner.send" not in _ids(marked)

    send = {
        "kind": "mail.send",
        "source": MAIL,
        "to": ["friend@example.org"],
        "subject": "Hello",
        "body": "Hi.",
    }
    sent = stack.call("propose", intent=send)
    assert sent["ok"], sent.get("error")
    assert [g["text"] for g in sent["guidance"] if g["id"] == "owner.send"] == [
        f"Sending rules: {SEND_TEXT}"
    ]


def test_start_names_how_many_facts_are_on_file_and_nothing_when_none(stack: Stack) -> None:
    assert "facts" not in stack.start()

    stack.ok("keep", kind="fact", subject="Ada Example", field="email", text="ada@example.org")
    again = stack.ok("start", agent="test")
    assert again["facts"]["text"] == "1 fact on file, about: Ada Example"
