"""T-7a: bounded triage index and continuation in a real tool session."""

import json

from tests.integration.conftest import MAIL, Stack

from chamberlain.limits import MAX_REPLY_CHARS, OPEN_CARD_GOAL_CHARS


def test_start_pages_the_open_cards_in_update_order_and_keeps_a_snapshot(stack: Stack) -> None:
    stack.start()
    cards = []
    for index in range(26):
        stack.clock.advance(seconds=1)
        card = stack.ok(
            "card",
            op="create",
            fields={
                "title": f"Client {index} " + "ü" * 80,
                "goal": 'Review the "incoming"\n' + "material " * 25,
                "position": "FULL CARD POSITION",
                "recognise": 'References "CLIENT44" and ' + "sender " * 20,
            },
        )["card"]
        cards.append(card["handle"])
    stack.ok("card", op="close", card=cards.pop(13), outcome="Settled.")
    stack.fake.mail.add_folder(MAIL, "clients", "Client projects")
    stack.fake.mail.add_message(MAIL, internet_message_id="<new@x>", sender="new@example.org")
    stack.clock.advance(minutes=5)

    first = stack.call("start", agent="triage")
    assert first["ok"], first.get("error")
    data = first["data"]
    assert any(w["kind"] == "mail.new_unmatched" for w in data["work"])
    assert 0 < len(data["open_cards"]) < len(cards)
    assert data["more_cards"] == len(cards) - len(data["open_cards"])
    cursor = first["coverage"]["cursor"]
    assert first["next"][0]["args"] == {"cursor": cursor}
    session = data["session"]
    assert stack.call("next", cursor=cursor)["error"]["code"] == "request.bad_cursor"

    # A card updated between pages keeps its original position and text in this read.
    stack.clock.advance(seconds=1)
    stack.ok("card", op="update", card=cards[0], fields={"title": "Changed"})

    page = first
    index_lines = []
    folders = []
    while True:
        assert len(json.dumps(page, ensure_ascii=False, separators=(",", ":"))) <= MAX_REPLY_CHARS
        data = page["data"]
        index_lines.extend(data.get("open_cards", []))
        for group in data.get("folders", []):
            assert group["content"]["kind"] == "mail.folder"
            folders.extend(group["content"]["text"].split("\n"))
        assert data["more_cards"] == len(cards) - len(index_lines)
        assert data["more_folders"] == 2 - len(folders)
        if page["coverage"]["complete"]:
            break
        page = stack.call("next", session=session, cursor=page["coverage"]["cursor"])
        assert page["ok"], page.get("error")
        assert not page["data"]["work"]

    fields = [line.split(" | ") for line in index_lines]
    assert [f[0] for f in fields] == list(reversed(cards))
    assert fields[-1][1].startswith("Client 0 ")
    assert all(
        len(f) == 4
        and len(f[2]) == OPEN_CARD_GOAL_CHARS
        and "\n" not in f[2]
        and f[3].startswith('References "CLIENT44"')
        for f in fields
    )
    assert set(folders) == {"f-archive | Archive", "clients | Client projects"}


def test_a_later_session_the_same_day_gets_a_note_when_cards_and_folders_are_unchanged(
    stack: Stack,
) -> None:
    stack.start()
    card = stack.ok("card", op="create", fields={"title": "Lease", "recognise": "landlord"})["card"]
    stack.fake.mail.add_folder(MAIL, "clients", "Client projects")
    stack.fake.mail.add_message(MAIL, internet_message_id="<new@x>", sender="new@example.org")
    stack.clock.advance(minutes=5)

    first = stack.call("start", agent="one")["data"]
    assert len(first["open_cards"]) == 1
    assert "index_unchanged" not in first

    stack.clock.advance(hours=1)
    second = stack.call("start", agent="two")["data"]
    assert "open_cards" not in second
    assert "folders" not in second
    assert second["index_unchanged"].startswith("open cards and folders unchanged since ")
    assert second["triage_rules"]  # the rules still arrive: they are per session

    stack.clock.advance(minutes=1)
    asked = stack.call("start", agent="three", full_index=True)["data"]
    assert len(asked["open_cards"]) == 1
    assert "index_unchanged" not in asked

    stack.clock.advance(minutes=1)
    stack.ok("card", op="update", card=card["handle"], fields={"goal": "Renew it"})
    changed = stack.call("start", agent="four")["data"]
    assert changed["open_cards"][0].split(" | ")[2] == "Renew it"
    assert "index_unchanged" not in changed

    stack.clock.advance(hours=24)
    next_day = stack.call("start", agent="five")["data"]
    assert len(next_day["open_cards"]) == 1


def test_an_index_counts_as_delivered_only_once_a_session_has_read_all_of_it(stack: Stack) -> None:
    stack.start()
    for index in range(26):
        stack.clock.advance(seconds=1)
        fields = {"title": f"Client {index}", "goal": "material " * 25, "recognise": "sender " * 20}
        stack.ok("card", op="create", fields=fields)
    stack.fake.mail.add_message(MAIL, internet_message_id="<new@x>", sender="new@example.org")
    stack.clock.advance(minutes=5)

    abandoned = stack.call("start", agent="one")
    assert abandoned["coverage"]["cursor"]

    stack.clock.advance(minutes=1)
    walker = stack.call("start", agent="two")
    assert walker["data"]["open_cards"]  # the first one's abandoned page did not stand for it
    page = walker
    while not page["coverage"]["complete"]:
        page = stack.call(
            "next", session=walker["data"]["session"], cursor=page["coverage"]["cursor"]
        )
        assert page["ok"], page.get("error")

    stack.clock.advance(minutes=1)
    later = stack.call("start", agent="three")["data"]
    assert "open_cards" not in later
    assert "index_unchanged" in later
