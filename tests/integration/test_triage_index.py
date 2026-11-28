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
        index_lines.extend(data["open_cards"])
        folders.extend(data["folders"])
        assert data["more_cards"] == len(cards) - len(index_lines)
        assert data["more_folders"] == 2 - len(folders)
        if page["coverage"]["complete"]:
            break
        page = stack.call("next", session=session, cursor=page["coverage"]["cursor"])
        assert page["ok"], page.get("error")
        assert not page["data"]["work"]

    assert [line["handle"] for line in index_lines] == list(reversed(cards))
    assert index_lines[-1]["title"].startswith("Client 0 ")
    assert all(
        set(line) == {"handle", "title", "goal", "recognise"}
        and len(line["goal"]) == OPEN_CARD_GOAL_CHARS
        and "\n" not in line["goal"]
        and line["recognise"].startswith('References "CLIENT44"')
        for line in index_lines
    )
    assert {folder["id"] for folder in folders} == {"f-archive", "clients"}
