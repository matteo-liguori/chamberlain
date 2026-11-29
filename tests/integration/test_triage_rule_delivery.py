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
