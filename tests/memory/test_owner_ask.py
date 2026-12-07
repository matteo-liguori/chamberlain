"""Actions that wait for the owner: reminders and questions."""

import sqlite3
from pathlib import Path
from typing import Any

import pytest
from memory_helpers import SESSION

from chamberlain.app.core import App
from chamberlain.ports.clock import ManualClock
from chamberlain.store.db import DB_NAME, connect, transaction
from chamberlain.store.migrate import discover, migrate
from support.wired import call_json

ASK = "Sam (landlord, 27 Nov 14:08) asks which day the boiler engineer can come in"


def named(app: App, card: str, title: str) -> dict[str, Any]:
    """An open action of the card as `open` shows it; card writes reply with a compact ack."""
    actions = call_json(app, "open", session=SESSION, handle=card, part="summary")["view"][
        "actions"
    ]
    return next(a for a in actions if a["title"] == title)


def call(app: App, **request: Any) -> dict[str, Any]:
    reply = app.call("card", {"session": SESSION, **request})
    return reply.model_dump(mode="json", exclude_none=True)


@pytest.mark.usefixtures("session")
def test_an_owner_ask_round_trips_and_keeps_its_kind_until_changed(app: App) -> None:
    card = call(app, op="create", fields={"title": "Boiler repair"})["data"]["card"]
    call(app, op="add_action", card=card["handle"], action_fields={"title": ASK, "ask": "question"})
    action = named(app, card["handle"], ASK)
    assert action["ask"] == "question"
    plain = call(app, op="add_action", card=card["handle"], action_fields={"title": "File it"})
    assert plain["data"]["action"]["state"] == "open"
    assert named(app, card["handle"], "File it").get("ask") is None

    call(
        app,
        op="update_action",
        action=action["handle"],
        action_fields={"title": ASK + " (asked again)"},
    )
    assert named(app, card["handle"], ASK + " (asked again)")["ask"] == "question"

    refused = call(app, op="finish_action", action=action["handle"])
    assert refused["ok"] is False  # finishing always needs the owner's answer as the outcome
    finished = call(
        app, op="finish_action", action=action["handle"], outcome="Owner: University of Geneva."
    )
    assert finished["ok"] is True
    assert finished["data"]["action"]["state"] == "done"

    call(
        app,
        op="update_action",
        action=plain["data"]["action"]["handle"],
        action_fields={"ask": "reminder"},
    )
    assert named(app, card["handle"], "File it")["ask"] == "reminder"
    call(
        app,
        op="update_action",
        action=plain["data"]["action"]["handle"],
        action_fields={"ask": None},
    )
    assert named(app, card["handle"], "File it").get("ask") is None


def test_the_migrations_give_existing_actions_for_owner_0_and_a_question(tmp_path: Path) -> None:
    clock = ManualClock()
    before = [m for m in discover() if m.version < 290]
    connection = connect(tmp_path / DB_NAME)
    try:
        migrate(connection, clock, migrations=before)
        with transaction(connection):
            connection.execute(
                "INSERT INTO cards (handle, title, created_at, updated_at) "
                "VALUES ('card_aaaaaaaa', 'Old', '2026-01-01T00:00:00Z', '2026-01-01T00:00:00Z')"
            )
            connection.execute(
                "INSERT INTO actions (handle, card, title, created_at, updated_at) VALUES "
                "('act_aaaaaaaa', 'card_aaaaaaaa', 'Old step', '2026-01-01T00:00:00Z', "
                "'2026-01-01T00:00:00Z')"
            )
        assert migrate(connection, clock) == [m.version for m in discover() if m.version >= 290]
        row = connection.execute("SELECT for_owner, ask, permission_grant FROM actions").fetchone()
        assert tuple(row) == (0, "question", None)
        card = connection.execute("SELECT title, recognise FROM cards").fetchone()
        assert tuple(card) == ("Old", "")
        frozen = [r["name"] for r in connection.execute("PRAGMA table_info(run_reports)")]
        assert "frozen_at" in frozen
        with pytest.raises(sqlite3.IntegrityError), transaction(connection):
            connection.execute("UPDATE actions SET for_owner = 2")
    finally:
        connection.close()
