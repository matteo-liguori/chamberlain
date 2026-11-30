"""Upkeep rotation: docs/contracts/06-memory.md (Upkeep rotation)."""

import sqlite3
from datetime import timedelta
from typing import Any

from chamberlain.app.context import Context
from chamberlain.app.core import App
from chamberlain.domain.handles import HandleKind
from chamberlain.memory import refs, rotation
from chamberlain.memory.cards import CardService
from chamberlain.ports.clock import ManualClock
from chamberlain.runs.models import PassKind
from chamberlain.runs.schedule import ScheduleSpec, set_schedule
from chamberlain.store.db import MEMORY, connect
from chamberlain.store.migrate import discover, migrate


def _checked(db: sqlite3.Connection, card: str) -> str:
    return str(db.execute("SELECT checked_at FROM cards WHERE handle = ?", (card,)).fetchone()[0])


def test_migration_seeds_checked_at_from_updated_at(clock: ManualClock) -> None:
    db = connect(MEMORY)
    before = [m for m in discover() if m.version < 450]
    migrate(db, clock, backup_dir=None, migrations=before)
    db.execute(
        "INSERT INTO cards (handle, title, created_at, updated_at) "
        "VALUES ('card_0000000000000001', 'Old', '2026-01-01T00:00:00Z', '2026-01-02T03:04:05Z')"
    )
    migrate(db, clock, backup_dir=None)
    assert _checked(db, "card_0000000000000001") == "2026-01-02T03:04:05Z"
    db.close()


def test_a_card_write_resets_the_check_but_opening_and_linking_do_not(
    app: App, ctx: Context, clock: ManualClock, session: str
) -> None:
    db = ctx.db
    created = CardService(db, clock).create(title="Lease")
    handle = created.handle
    started = _checked(db, handle)

    def call(tool: str, **args: Any) -> Any:
        reply = app.call(tool, {"session": session, **args})
        assert reply.ok, reply.error
        return reply.data

    clock.advance(hours=240)
    call("open", handle=handle, part="summary")
    message = refs.remember(db, clock, HandleKind.MESSAGE, "mail:test", "loc-1")
    call("card", op="link", card=handle, ref=message)
    assert _checked(db, handle) == started  # looked at and linked, but nobody reviewed it

    written = call("card", op="update", card=handle, fields={"position": "Waiting on landlord"})
    assert _checked(db, handle) > started
    after_write = _checked(db, handle)

    clock.advance(hours=240)
    version = written.card.version
    kept = call("card", op="check", card=handle, outcome="Still waiting on the landlord.")
    assert _checked(db, handle) > after_write
    assert kept.card.version == version  # nothing about the card changed
    audit = db.execute(
        "SELECT subject, summary FROM audit_log WHERE kind = 'card.checked'"
    ).fetchall()
    assert [(r["subject"], "landlord" in r["summary"]) for r in audit] == [(handle, True)]


def test_rotation_takes_the_oldest_checked_open_cards_sized_by_the_cycle(
    ctx: Context, clock: ManualClock
) -> None:
    for name in ("morning", "noon", "evening"):
        set_schedule(ctx, ScheduleSpec(name, PassKind.MAIL, "07:00", "UTC"))
    set_schedule(ctx, ScheduleSpec("off", PassKind.MAIL, "09:00", "UTC", enabled=False))
    cards = CardService(ctx.db, clock)
    handles = [cards.create(title=f"Card {i:02}").handle for i in range(26)]
    for index, card in enumerate(handles):  # card 00 is the oldest checked
        stamp = (clock.now() - timedelta(days=30 - index)).strftime("%Y-%m-%dT%H:%M:%SZ")
        ctx.db.execute("UPDATE cards SET checked_at = ? WHERE handle = ?", (stamp, card))
    cards.close(handles[0], None, "Done.")

    assert rotation.passes_in_cycle(ctx.db) == 12  # three enabled passes a day for four days
    assert rotation.rotation_size(25, 12) == 3  # 25 open cards: ceil(25 / 12)
    picked = rotation.rotation_cards(ctx.db, clock.now())
    assert [c.handle for c in picked] == handles[1:4]  # the closed card is never offered
