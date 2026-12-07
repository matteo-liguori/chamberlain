"""What waits for the owner is led at the start of a session (docs/contracts/06-memory.md)."""

from typing import Any

from runs_rig import MAIL, Rig

from chamberlain.app.wiring import run_tick
from chamberlain.limits import ACTION_TITLE_MAX
from chamberlain.schema.tools import OWNER_ASKS_MAX

ASK = "Sam (landlord, 05 Jan 06:00) asks which day the boiler engineer can come in"


def ask(rig: Rig, title: str, card_title: str = "Boiler repair") -> str:
    card = rig.call("card", op="create", fields={"title": card_title})
    assert card["ok"], card
    added = rig.call(
        "card",
        op="add_action",
        card=card["data"]["card"]["handle"],
        action_fields={"title": title, "ask": "question"},
    )
    assert added["ok"], added
    return added["data"]["action"]["handle"]


def chat(rig: Rig) -> dict[str, Any]:
    rig.session = None
    started = rig.start()
    assert started["ok"], started
    return started


def guidance(reply: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {g["id"]: g for g in reply.get("guidance", [])}


def test_owner_waiting_leads_a_start_only_when_something_waits(rig: Rig) -> None:
    quiet = chat(rig)
    assert "waiting_for_you" not in quiet["data"]
    assert "owner.waiting" not in guidance(quiet)

    ask(rig, ASK)
    busy = chat(rig)
    assert [a["title"] for a in busy["data"]["waiting_for_you"]] == [ASK]
    assert "word for word" in guidance(busy)["owner.waiting"]["text"]
    rig.session = None
    scheduled = rig.start(purpose="scheduled", scheduled_day="2026-01-05")
    assert "text" in guidance(scheduled)["owner.waiting"]  # any purpose

    # Many long asks beside a full list of work: the start still fits, lists the oldest asks
    # and says how many more there are, and the rule comes in full.
    for number in range(OWNER_ASKS_MAX + 2):
        rig.clock.advance(minutes=1)
        ask(rig, f"{number:02d} " + "x" * (ACTION_TITLE_MAX - 3))
    due = rig.call("card", op="create", fields={"title": "Chores " + "y" * 60})
    for number in range(6):
        rig.call(
            "card",
            op="add_action",
            card=due["data"]["card"]["handle"],
            action_fields={
                "title": f"Chore {number} " + "z" * 140,
                "due_at": "2026-01-05T06:00:00Z",
            },
        )
    for number in range(8):
        rig.fake.mail.add_message(
            MAIL, internet_message_id=f"<m{number}@x>", subject="s" * 150, date=rig.clock.now()
        )
    rig.clock.advance(minutes=1)
    run_tick(rig.app)
    full = chat(rig)
    assert full["ok"], full
    assert len(full["data"]["work"]) >= 3
    assert full["data"]["waiting_for_you"][0]["title"] == ASK
    assert len(full["data"]["waiting_for_you"]) == OWNER_ASKS_MAX
    assert full["data"]["waiting_more"] == 3
    assert "text" in guidance(full)["owner.waiting"]  # the full rule, not a pointer
