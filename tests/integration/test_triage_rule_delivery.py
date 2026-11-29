"""Fresh agents receive the owner's mail rules before they decide among pending messages."""

import json

from tests.integration.conftest import MAIL, Stack

from chamberlain.limits import MAX_REPLY_CHARS


def test_triage_index_pages_full_owner_instructions_once(stack: Stack) -> None:
    owner_text = "Follow the mailbox classification table. " * 120 + "Keep disputed items pending."
    plain = "Keep today's decisions on the card. " * 24
    private = stack.root / "config" / "owner-instructions.yaml"
    private.parent.mkdir(parents=True, exist_ok=True)
    private.write_bytes(
        json.dumps({"topics": {"Mail policy": owner_text, "General practice": plain}}).encode()
    )
    stack.fake.mail.add_message(MAIL, internet_message_id="<new@example.org>")

    page = stack.call("start", agent="mailproof", purpose="scheduled")
    assert page["ok"], page.get("error")
    sid = page["data"]["session"]
    assert any(item["kind"] == "mail.new_unmatched" for item in page["data"]["work"])
    start_parts = [g["text"] for g in page.get("guidance", []) if g.get("id") == "owner.start"]
    assert "".join(p.split(") ", 1)[1] for p in start_parts) == "General practice: " + plain.strip()
    assert page["coverage"]["cursor"]
    read: dict[str, list[str]] = {}
    while True:
        assert len(json.dumps(page, separators=(",", ":"), ensure_ascii=False)) <= MAX_REPLY_CHARS
        for piece in page["data"].get("triage_rules", []):
            read.setdefault(piece["id"], []).append(piece["text"])
        cursor = page["coverage"].get("cursor")
        if not cursor:
            break
        page = stack.call("next", session=sid, cursor=cursor)
        assert page["ok"], page.get("error")
    assert "".join(read["owner.mail"]) == "Mail policy: " + owner_text
    assert "open cards" in "".join(read["mail.unmatched"])

    repeated = stack.call("start", agent="mailproof", purpose="scheduled", resume=sid)
    assert repeated["ok"], repeated.get("error")
    assert "triage_rules" not in repeated["data"]
    assert all(g["id"] != "owner.start" for g in repeated.get("guidance", []))
    looked_up = stack.ok("guide", session=sid, id="owner.start")
    assert looked_up["rules"][0]["text"] == "General practice: " + plain.strip()


def test_triage_index_pages_to_the_end_beside_large_owner_groups(stack: Stack) -> None:
    """Groups that ride on other replies must not squeeze this index off every page."""

    def text(word: str, size: int) -> str:
        return (f"{word} " * size)[:size].strip()

    owner = {
        "Start habits": text("start", 2800),
        "Calendar habits": text("calendar", 1450),
        "Report habits": text("report", 700),
        "Mail policy": text("mail", 1250),
    }
    private = stack.root / "config" / "owner-instructions.yaml"
    private.parent.mkdir(parents=True, exist_ok=True)
    private.write_bytes(json.dumps({"topics": owner}).encode())
    stack.start(purpose="interactive")
    cards = [
        stack.ok("card", op="create", fields={"title": f"Project {i:02}", "goal": "Tidy"})["card"][
            "handle"
        ]
        for i in range(20)
    ]
    folders = [f"folder{i:02}" for i in range(70)]
    for name in folders:
        stack.fake.mail.add_folder(MAIL, name, f"Filing {name}")
    stack.fake.mail.add_message(MAIL, internet_message_id="<new@example.org>")

    stack.clock.advance(hours=2)
    page = stack.call("start", agent="indexproof", purpose="scheduled")
    assert page["ok"], page.get("error")
    sid = page["data"]["session"]
    rules: list[str] = []
    lines: list[str] = []
    while True:
        assert len(json.dumps(page, separators=(",", ":"), ensure_ascii=False)) <= MAX_REPLY_CHARS
        data = page["data"]
        rules += [f"{r['id']}:{r['part']}/{r['parts']}" for r in data.get("triage_rules", [])]
        lines += [c.split(" | ")[0] for c in data.get("open_cards", [])]
        for group in data.get("folders", []):
            lines += [row.split(" | ")[0] for row in group["content"]["text"].split("\n")]
        cursor = page["coverage"].get("cursor")
        if not cursor:
            break
        page = stack.call("next", session=sid, cursor=cursor, limit=1)
        assert page["ok"], page.get("error")
    assert len(rules) == len(set(rules))
    assert {r.split(":")[0] for r in rules} == {"mail.unmatched", "owner.mail"}
    assert len(lines) == len(set(lines))
    assert set(cards + folders) <= set(lines)
