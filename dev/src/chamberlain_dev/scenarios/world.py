"""The scenarios' fake world, kept in a file.

The agent's tool server is a new process for every turn, and the runner and its checks are
others, so the one `FakeProvider` is pickled under the data root: each port call loads it,
makes the call and saves it. Only the runner's own scenario data root ever holds one.
"""

import os
import pickle
import threading
from collections.abc import Callable
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, cast
from uuid import uuid4

from chamberlain.app.context import SourceRouter
from chamberlain.connections import open_app
from chamberlain.connections.load import atomic_write, dump_connections, profile_path
from chamberlain.connections.model import (
    Connections,
    GoogleCalendarSource,
    MailSyncConfig,
    ReviewConfig,
    ScheduleConfig,
    ThunderbirdContactsSource,
    ThunderbirdMailSource,
    TickConfig,
)
from chamberlain.ports.clock import ManualClock, SystemClock
from chamberlain_dev.fakes import FakeProvider

OWNER = "owner@example.test"
FAMILY = "family@example.test"
MAIL, WORK, HOME, PEOPLE = "mail:main", "calendar:work", "calendar:home", "contacts:main"
WORLD_FILE = "fake-world.pickle"
"""Kept beside the data root, not in it: the sweeper moves a stray file out of the root."""
LOCK = threading.RLock()
PASS_NAME = "morning"


def load(root: Path) -> FakeProvider:
    """The world as the last port call left it, on the real clock (the app runs on it too)."""
    with (root.parent / WORLD_FILE).open("rb") as stream:
        provider = cast(FakeProvider, pickle.load(stream))
    provider.clock.set(SystemClock().now())
    return provider


def save(root: Path, provider: FakeProvider) -> None:
    path = root.parent / WORLD_FILE
    pending = path.with_name(f"{uuid4().hex}.tmp")
    pending.write_bytes(pickle.dumps(provider))
    os.replace(pending, path)


class _Port:
    """One of the fake's ports, whose every call runs on the stored world and stores it again."""

    def __init__(self, root: Path, part: str) -> None:
        self._root, self._part = root, part

    def __getattr__(self, name: str) -> Any:
        def call(*args: Any, **kwargs: Any) -> Any:
            with LOCK:
                provider = load(self._root)
                try:
                    return getattr(getattr(provider, self._part), name)(*args, **kwargs)
                finally:
                    save(self._root, provider)

        return call


def router(root: Path) -> SourceRouter:
    """The sources `open_app(root, sources=…)` serves: the stored fake world."""
    mail, calendar, contacts = (
        cast(Any, _Port(root, part)) for part in ("mail", "calendar", "contacts")
    )
    return SourceRouter(
        mail={MAIL: mail}, calendar={WORK: calendar, HOME: calendar}, contacts={PEOPLE: contacts}
    )


def _profile(root: Path, now: datetime) -> Connections:
    """What a real installation's profile looks like, with a pass that fell due an hour ago."""
    due = max(now - timedelta(hours=1), now.replace(hour=0, minute=0))
    mailbox = ThunderbirdMailSource(
        account_id="main",
        mailbox=OWNER,
        inbox_folder_id="f-inbox",
        sent_folder_id="f-sent",
        draft_folder_id="f-drafts",
        trash_folder_id="f-trash",
    )
    return Connections(
        timezone="UTC",
        tick=TickConfig(agent="claude"),
        review=ReviewConfig(enabled=False),
        mail_sync=MailSyncConfig(delivery_check=False),
        bridge_dir=str(root / "bridge"),
        schedules=(
            ScheduleConfig(name=PASS_NAME, kind="mail", at=f"{due:%H:%M}", presync_minutes=0),
        ),
        sources={
            MAIL: mailbox,
            WORK: GoogleCalendarSource(account=OWNER, calendar_id="primary"),
            HOME: GoogleCalendarSource(account=FAMILY, calendar_id="primary"),
            PEOPLE: ThunderbirdContactsSource(address_book_ids=("book",)),
        },
    )


def build(root: Path, seed: Callable[[FakeProvider], None]) -> None:
    """A new data root: the profile, and the fake world `seed(provider)` fills."""
    now = SystemClock().now()
    atomic_write(profile_path(root), dump_connections(_profile(root, now)))
    provider = FakeProvider()
    provider.clock.set(now)
    provider.mail.add_source(MAIL)
    provider.mail.set_address(MAIL, OWNER)
    provider.calendar.add_source(WORK, OWNER)
    provider.calendar.add_source(HOME, FAMILY)
    provider.contacts.add_source(PEOPLE)
    seed(provider)
    save(root, provider)
    # The schedule is recorded as of yesterday: a pass that fell due before its schedule existed
    # is never planned, and a real owner's schedule is months old.
    open_app(root, clock=ManualClock(now - timedelta(days=1)), sources=router(root)).close()
