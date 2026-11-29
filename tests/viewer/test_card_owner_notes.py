"""A card note passes from the owner in the viewer to the agent in a later scheduled pass."""

from typing import Any

from viewer_rig import Rig

from chamberlain.app.wiring import COMPACTORS, run_tick
from chamberlain.memory.sweeper import sweep
from chamberlain.runs import repo as runs_repo
from chamberlain.store.db import connect
from chamberlain.store.migrate import discover, migrate


def test_card_notes_wait_for_their_own_acknowledgement_or_withdrawal(rig: Rig) -> None:
    def call(tool: str, **request: Any) -> dict[str, Any]:
        reply = rig.app.call(tool, request).model_dump(mode="json", exclude_none=True)
        assert reply["ok"], reply
        return reply["data"]

    session = call("start", agent="setup")["session"]
    card = call("card", session=session, op="create", fields={"title": "Supplier"})["card"][
        "handle"
    ]
    other = call("card", session=session, op="create", fields={"title": "Another"})["card"][
        "handle"
    ]
    text = "Please check the exact terms.\n" + "x" * 1_900
    assert rig.call("POST", "/api/notes", {"text": text}).status == 400
    assert rig.call("POST", "/api/notes", {"text": "Where?", "card": None}).status == 400
    assert (
        rig.call("POST", "/api/notes", {"text": "Where?", "card": "card_ffffffffffffffff"}).status
        == 400
    )
    assert rig.call("POST", "/api/notes", {"text": "General note"}).status == 200
    numbers = []
    for note in (text, "An instruction I may change"):
        made = rig.call("POST", "/api/notes", {"text": note, "card": card})
        assert made.status == 200, made.body
        numbers.append(made.body["id"])
    assert [row["text"] for row in rig.call("GET", "/api/notes").body["notes"]] == ["General note"]

    run_tick(rig.app)
    rig.clock.advance(hours=15 * 24)
    sweep(rig.app.context, rig.clock.now(), compactors=COMPACTORS)
    run_tick(rig.app)
    assert rig.call("GET", "/api/notes").body["notes"] == []
    selected = rig.call("GET", f"/api/cards?card={card}").body["cards"][0]
    assert [(note["id"], note["text"]) for note in selected["owner_notes"]] == [
        (numbers[0], text),
        (numbers[1], "An instruction I may change"),
    ]
    assert rig.call("GET", f"/api/cards?card={other}").body["cards"][0]["owner_notes"] == []

    started = call(
        "start",
        agent="scheduled",
        purpose="scheduled",
        scheduled_day=rig.clock.now().date().isoformat(),
    )
    session = started["session"]
    work = [item for item in started["work"] if item["kind"] == "user.note"]
    assert len(work) == 2
    assert {item["subject"] for item in work} == {card}
    opened = call("open", session=session, handle=card)
    assert [note["id"] for note in opened["owner_notes"]] == numbers
    assert opened["owner_notes_total"] == 2
    by_number = {int(item["summary"].split("#")[1].split()[0]): item for item in work}
    first, second = (by_number[number] for number in numbers)
    assert first["next"]["tool"] == "open"
    assert call("open", session=session, **first["next"]["args"])["content"]["text"] == text

    close_request = {"session": session, "op": "close", "card": card, "outcome": "Resolved."}
    blocked = rig.app.call("card", close_request)
    assert not blocked.ok
    assert blocked.error is not None
    assert "pending note" in blocked.error.message
    call("next", session=session, handled=[first["event"]])
    assert [note["id"] for note in call("open", session=session, handle=card)["owner_notes"]] == [
        numbers[1],
    ]
    assert not rig.app.call("card", close_request).ok

    withdrawn = rig.call("POST", f"/api/notes/{numbers[1]}/withdraw", {})
    assert withdrawn.status == 200
    assert "content" not in call("open", session=session, **second["next"]["args"])
    assert "owner_notes" not in call("open", session=session, handle=card)
    assert "state" in call("card", **close_request)["card"]["changed"]
    assert call("open", session=session, handle=card)["view"]["state"] == "closed"
    assert rig.call("POST", "/api/notes", {"text": "Too late", "card": card}).status == 400


def test_migration_preserves_general_notes_and_their_existing_event_numbers(rig: Rig) -> None:
    db = connect(":memory:")
    try:
        migrations = discover()
        migrate(
            db, rig.clock, backup_dir=None, migrations=[m for m in migrations if m.version < 420]
        )
        db.execute(
            "INSERT INTO user_notes (id, text, state, created_at) VALUES "
            "(7, 'Still pending', 'open', '2026-01-01T09:00:00Z'), "
            "(9, 'Withdrawn', 'withdrawn', '2026-01-01T09:00:00Z')"
        )
        migrate(db, rig.clock, backup_dir=None)
        old = runs_repo.notes_since(db, "2026-01-01")
        assert [(note.id, note.state, note.card) for note in old] == [
            (9, "withdrawn", None),
            (7, "open", None),
        ]
        runs_repo.delete_notes_before(db, "2026-01-05")
        number = runs_repo.insert_note(db, "New note", "2026-01-05T09:00:00Z", None)
        assert number > 9
    finally:
        db.close()
