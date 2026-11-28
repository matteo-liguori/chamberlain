"""The batch's next call lists every new message with its suggested card; the agent links."""

import pytest
from tests.integration.conftest import MAIL, Stack


@pytest.mark.parametrize("count", [1, 30])
def test_the_triage_item_lists_new_mail_with_the_suggested_card_and_its_title(
    stack: Stack, count: int
) -> None:
    stack.session = stack.start()["session"]
    card = stack.ok("card", op="create", fields={"title": "Roof repair"})["card"]["handle"]
    stack.fake.mail.add_message(
        MAIL,
        internet_message_id="<orig@x>",
        sender="orig@example.org",
        subject="Original roof proposal",
    )
    original = stack.ok("find", scope="mail", query="Original roof proposal")["hits"][0]
    stack.ok("card", op="link", card=card, ref=original["handle"])
    stack.fake.mail.add_message(
        MAIL,
        internet_message_id="<r@x>",
        in_reply_to="<orig@x>",
        sender="new@example.org",
        subject="A different subject",
    )
    for n in range(count - 1):
        stack.fake.mail.add_message(
            MAIL, internet_message_id=f"<o{n}@x>", sender=f"o{n}@example.org"
        )
    stack.clock.advance(minutes=5)
    work = stack.ok("next")["work"]
    item = next(w for w in work if w["kind"].startswith("mail."))
    listed = stack.ok("find", **item["next"]["args"])["hits"]
    suggested = [h for h in listed if h.get("suggested_card")]
    assert suggested, "the reply to a linked message carries its card"
    assert {h["suggested_card"] for h in suggested} == {card}
    assert all("Roof repair" in h["summary"] for h in suggested)
    assert any("A different subject" in h["content"]["text"] for h in suggested)
