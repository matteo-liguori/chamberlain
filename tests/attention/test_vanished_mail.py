# pyright: reportAttributeAccessIssue=false
"""Pending mail that left the mailbox is cleared after a few days (A-31)."""

from typing import Any

import pytest

from chamberlain.app.context import Context
from chamberlain.attention import repo, tick, vanished
from chamberlain.connectors.fake import FakeProvider
from chamberlain.ports.clock import ManualClock

SOURCE = "mail:test"


@pytest.fixture(autouse=True)
def _sources(ctx: Context) -> None:
    now = ctx.clock.now().strftime("%Y-%m-%dT%H:%M:%SZ")
    for source in ("mail:test", "calendar:test", "contacts:test"):
        ctx.db.execute(
            "INSERT OR IGNORE INTO sources (id, kind, connector, created_at, updated_at) "
            "VALUES (?, ?, 'fake', ?, ?)",
            (source, source.split(":")[0], now, now),
        )


def pending(ctx: Context) -> list[str]:
    rows = ctx.db.execute("SELECT message_key FROM mail_seen WHERE triaged = 0").fetchall()
    return sorted(r["message_key"] for r in rows)


def test_a31_mail_gone_for_three_days_stops_re_raising_but_mail_that_returns_stays(
    ctx: Context, fake: FakeProvider, clock: ManualClock
) -> None:
    tick.tick(ctx, force=True)
    clock.advance(minutes=5)
    for name in ("deleted", "moved", "flicker", "kept"):
        fake.mail.add_message(SOURCE, internet_message_id=f"<{name}@x>", date=clock.now())
    clock.advance(minutes=5)
    tick.tick(ctx, force=True)
    assert len(pending(ctx)) == 4
    world = fake.world.mail[SOURCE]
    fake.world.folder(SOURCE, "f-trash")

    def of(name: str) -> Any:
        return next(m for m in world if m.internet_message_id == f"<{name}@x>")

    world.remove(of("deleted"))
    of("moved").folder_id = "f-trash"
    held = of("flicker")
    world.remove(held)

    clock.advance(hours=25)
    tick.tick(ctx, force=True)
    assert len(pending(ctx)) == 4  # gone, but not for three days

    world.append(held)  # the folder had only not synced: it is back
    clock.advance(hours=25)
    tick.tick(ctx, force=True)
    world.remove(held)
    assert len(pending(ctx)) == 4

    clock.advance(hours=50)
    tick.tick(ctx, force=True)
    assert pending(ctx) == ["flicker@x", "kept@x"]  # flicker was seen again two days ago
    clock.advance(hours=30)
    tick.tick(ctx, force=True)
    assert pending(ctx) == ["kept@x"]
    row = ctx.db.execute("SELECT disposition FROM mail_seen WHERE message_key = 'deleted@x'")
    assert row.fetchone()["disposition"] == "dismissed"
    assert [b.count for b in repo.mail_batches(ctx.db)] == [1]


def test_a31_a_source_whose_folders_did_not_sync_clears_nothing(
    ctx: Context, fake: FakeProvider, clock: ManualClock
) -> None:
    tick.tick(ctx, force=True)
    clock.advance(minutes=5)
    fake.mail.add_message(SOURCE, internet_message_id="<away@x>", date=clock.now())
    clock.advance(minutes=5)
    tick.tick(ctx, force=True)
    fake.world.mail[SOURCE].clear()
    ctx.db.execute(
        "INSERT OR REPLACE INTO mail_sync_folders "
        "(source_id, folder_id, name, role, attempted_at, failure) "
        "VALUES (?, 'f-inbox', 'Inbox', 'inbox', ?, 'timed out')",
        (SOURCE, ctx.clock.now().strftime("%Y-%m-%dT%H:%M:%SZ")),
    )
    clock.advance(hours=96)
    vanished.clear_gone(ctx)
    assert pending(ctx) == ["away@x"]
