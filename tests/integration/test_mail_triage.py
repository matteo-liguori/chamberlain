"""The batch's next call lists every new message with its suggested card; the agent links."""

from datetime import timedelta

import pytest
from tests.integration.conftest import CALENDAR, MAIL, Stack

from chamberlain.memory.repo import cards_for_ref
from chamberlain.writes.confirm import confirm_grant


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


def test_a_firm_date_from_new_mail_is_checked_added_and_linked(stack: Stack) -> None:
    starts = stack.clock.now() + timedelta(days=9, hours=2)
    ends = starts + timedelta(hours=1)
    subject = "Roof inspection confirmed"
    stack.fake.mail.add_message(
        MAIL,
        internet_message_id="<confirmed-inspection@example.org>",
        subject=subject,
        body=f"The inspection is booked for {starts.isoformat()} to {ends.isoformat()}.",
    )
    opened = stack.call("start", agent="calendarproof", purpose="scheduled")
    assert opened["ok"], opened.get("error")
    stack.session = opened["data"]["session"]
    assert any("check all calendars" in part["text"] for part in opened["data"]["triage_rules"])
    mail = next(item for item in opened["data"]["work"] if item["kind"] == "mail.new_unmatched")
    [message] = stack.ok("find", **mail["next"]["args"])["hits"]
    text = stack.ok("open", handle=message["handle"], part="body")["content"]["text"]
    assert starts.isoformat() in text

    window = {"since": (starts - timedelta(hours=1)).isoformat(), "until": ends.isoformat()}
    checked = stack.call("find", scope="calendar", **window)
    assert checked["ok"]
    assert checked["coverage"]["complete"]
    assert checked["data"]["hits"] == []
    proposed = stack.ok(
        "propose",
        intent={
            "kind": "calendar.create",
            "source": CALENDAR,
            "event": {
                "title": subject,
                "start": starts.isoformat(),
                "end": ends.isoformat(),
            },
        },
    )
    assert proposed["ready"] is False
    confirm_grant(
        stack.app.context, proposed["grant"], {"content_sha256": proposed["content_sha256"]}
    )
    result = stack.ok("do", operation=proposed["operation"])
    assert result["operation"]["state"] == "confirmed"
    [event] = stack.ok("find", scope="calendar", **window)["hits"]
    assert subject in event["content"]["text"]
    card = stack.ok("card", op="create", fields={"title": subject})["card"]["handle"]
    stack.ok("card", op="link", card=card, ref=message["handle"])
    stack.ok("card", op="link", card=card, ref=event["handle"])
    linked = stack.ok("open", handle=card)["linked_items"]
    assert {item["handle"] for item in linked} == {message["handle"], event["handle"]}
    lines = {item["handle"]: item["content"] for item in linked}
    assert subject in lines[event["handle"]]["text"]
    assert all(len(line["text"]) <= 100 and "|" in line["text"] for line in lines.values())


def test_pending_mail_survives_acknowledgement_and_paging(stack: Stack) -> None:
    stack.start()
    card = stack.ok(
        "card",
        op="create",
        fields={"title": "Roof repair", "recognise": "Filed as ROOF-21"},
    )["card"]["handle"]
    stack.ok(
        "card",
        op="add_action",
        card=card,
        action_fields={
            "title": "Confirm the inspection",
            "due_at": (stack.clock.now() - timedelta(days=1)).isoformat(),
        },
    )
    subjects = ("Unread page", "Routine FYI", "Obsolete offer", "ROOF-21 new quote")
    for n, subject in enumerate(subjects):
        stack.clock.advance(seconds=1)
        stack.fake.mail.add_message(
            MAIL,
            internet_message_id=f"<sample{n}@example.org>",
            subject=subject,
            sender="company@example.org",
            body=f"Details for {subject}",
        )
    stack.clock.advance(minutes=2)
    first = stack.call("start", purpose="scheduled")
    assert first["ok"], first.get("error")
    stack.session = first["data"]["session"]
    work = first["data"]["work"]
    assert work[0]["kind"] == "action.due"
    item = next(w for w in work if w["kind"] == "mail.new_unmatched")
    page = first
    guidance: dict[str, str] = {}
    while True:
        for part in page["data"].get("triage_rules", []):
            guidance[part["id"]] = guidance.get(part["id"], "") + part["text"]
        cursor = page.get("coverage", {}).get("cursor")
        if not cursor:
            break
        page = stack.call("next", cursor=cursor)
        assert page["ok"], page.get("error")
    assert "Leave unresolved mail pending." in guidance["mail.unmatched"]

    args = dict(item["next"]["args"], limit=3)
    assert args["pending_only"] is True
    listed = stack.call("find", **args)
    assert listed["ok"], listed.get("error")
    assert listed["coverage"]["cursor"], "One message is on a page the agent has not seen"
    hits = listed["data"]["hits"]
    assert [h["disposition"] for h in hits] == ["pending"] * 3
    link_hit, obsolete, routine = [hit["handle"] for hit in hits]
    body = stack.ok("open", handle=link_hit, part="body")
    assert "ROOF-21" in body["content"]["text"]

    decisions = [
        {"message": routine, "disposition": "handled"},
        {"message": obsolete, "disposition": "dismissed"},
        {"message": link_hit, "disposition": "linked", "card": card},
    ]
    stack.fake.mail.add_message(
        MAIL,
        internet_message_id="<late@example.org>",
        subject="Late arrival",
    )
    stack.clock.advance(minutes=2)
    after_ack = stack.ok("next", handled=[item["event"]], mail_decisions=decisions)
    assert cards_for_ref(stack.ctx.db, link_hit) == [card], "a linked decision links the message"
    late_batch = next(w for w in after_ack["work"] if w["kind"] == "mail.new_unmatched")
    assert late_batch["event"] != item["event"]
    late_hits = stack.ok("find", **late_batch["next"]["args"])["hits"]
    assert len(late_hits) == 1
    assert "Late arrival" in late_hits[0]["content"]["text"]
    stack.ok("next", handled=[late_batch["event"]])
    assert not any(w["kind"] == "mail.new_unmatched" for w in stack.ok("next")["work"])

    next_pass = stack.start(purpose="scheduled")
    pending = next(w for w in next_pass["work"] if w["kind"] == "mail.new_unmatched")
    carried = stack.ok("find", **pending["next"]["args"])["hits"]
    assert len(carried) == 2
    assert all(hit["disposition"] == "pending" for hit in carried)
    assert {hit["content"]["text"].split(":")[-1].strip() for hit in carried} == {
        "Late arrival",
        "Unread page",
    }
    history = stack.ok("find", scope="mail", source=MAIL, limit=25)["hits"]
    assert {hit["handle"]: hit["disposition"] for hit in history} == {
        link_hit: "linked",
        obsolete: "dismissed",
        routine: "handled",
        **{hit["handle"]: "pending" for hit in carried},
    }


def test_pending_mail_dated_within_a_second_is_listed(stack: Stack) -> None:
    # Arrival is stored to the second; a client date with a fraction past it must still be found.
    stack.start()
    for n in range(2):
        stack.fake.mail.add_message(
            MAIL,
            internet_message_id=f"<fraction{n}@example.org>",
            subject=f"Fraction {n}",
            date=stack.clock.now() + timedelta(seconds=n, milliseconds=400),
        )
    stack.clock.advance(minutes=2)
    first = stack.call("start", purpose="scheduled")
    assert first["ok"], first.get("error")
    item = next(w for w in first["data"]["work"] if w["kind"] == "mail.new_unmatched")
    listed = stack.ok("find", **item["next"]["args"])
    assert len(listed["hits"]) == 2
