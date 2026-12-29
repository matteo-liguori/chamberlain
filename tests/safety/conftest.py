"""The email-safety boundary: the real app over the fake world, called the way the agent calls it,
and the viewer called the way the owner's browser calls it. What counts is what reached the fake
mailbox and calendar."""

import json
from collections.abc import Iterator
from contextlib import closing
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest

from chamberlain.app.context import SourceRouter
from chamberlain.domain.calendar import EventFields
from chamberlain.domain.calendar import Response as Answer
from chamberlain.domain.mail import Address
from chamberlain.ports.clock import ManualClock
from chamberlain.store.migrate import stamp
from chamberlain.surface.viewer.app import ViewerApp
from chamberlain.writes import repo
from chamberlain.writes.models import WritePolicy
from chamberlain_dev.fakes import FakeProvider
from support.wired import Wired
from support.wsgi import ORIGIN, Response, call

MAIL = "mail:home"
CALENDAR = "calendar:home"
OWNER = "owner@example.org"
FRIEND = "friend@example.org"
STRANGER = "stranger@example.net"


class Safe(Wired):
    """One installation: a mailbox and a calendar that are the owner's, the agent's tool calls
    and the owner's viewer."""

    def __init__(self, root: Path) -> None:
        clock = ManualClock()
        self.fake = FakeProvider(clock)
        self.fake.mail.add_source(MAIL)
        self.fake.mail.set_address(MAIL, OWNER)
        self.fake.calendar.add_source(CALENDAR, OWNER)
        sources = SourceRouter(mail={MAIL: self.fake.mail}, calendar={CALENDAR: self.fake.calendar})
        super().__init__(root, clock=clock, sources=sources)
        db = self.ctx.db
        for source, kind in ((MAIL, "mail"), (CALENDAR, "calendar")):
            db.execute(
                "INSERT OR REPLACE INTO sources (id, kind, connector, label, binding_json, state, "
                "created_at, updated_at) VALUES (?, ?, 'fake', '', ?, 'enabled', ?, ?)",
                (source, kind, json.dumps({"address": OWNER}), stamp(clock), stamp(clock)),
            )
        self.token = "t" * 43
        self.viewer = ViewerApp(
            lambda: self.app.context, token=self.token, origin=ORIGIN, policy=WritePolicy()
        )
        self.start()

    # --- the world ------------------------------------------------------------------------

    def mail_in(self, subject: str, sender: str | Address = FRIEND, **fields: Any) -> str:
        """A message arrives; returns the handle the agent finds it by."""
        number = len(self.fake.world.mail[MAIL])
        self.fake.mail.add_message(
            MAIL, internet_message_id=f"<m{number}@example.org>", subject=subject,
            sender=sender, **fields,
        )  # fmt: skip
        hits = self.ok("find", scope="mail", query=subject)["hits"]
        return str(hits[0]["handle"])

    def event(self, title: str, *attendees: str, organiser: str | None = None) -> dict[str, Any]:
        """An event on the owner's calendar; returns `{handle, etag}` as the agent reads them."""
        start = self.clock.now() + timedelta(days=1)
        fields = EventFields(
            title=title, start=start, end=start + timedelta(hours=1), attendees=attendees
        )
        self.fake.calendar.add_event(
            CALENDAR,
            fields,
            organiser=organiser,
            my_response=Answer.NEEDS_ACTION if organiser else None,
        )
        hits = self.ok(
            "find", scope="calendar", query=title,
            since=self.clock.now().isoformat(), until=(start + timedelta(days=1)).isoformat(),
        )["hits"]  # fmt: skip
        view = self.ok("open", handle=hits[0]["handle"])["view"]
        return {"handle": view["handle"], "etag": view["etag"]}

    def know(self, *addresses: str) -> None:
        """People the owner has written to (as `recipients seed` learns from Sent)."""
        repo.seed_known_recipients(self.ctx.db, MAIL, addresses, stamp(self.clock))

    # --- the agent ------------------------------------------------------------------------

    def propose(self, **request: Any) -> dict[str, Any]:
        return self.ok("propose", **request)

    def send_intent(self, to: str = FRIEND, body: str = "See you at seven.") -> dict[str, Any]:
        return {"kind": "mail.send", "source": MAIL, "to": [to], "subject": "Dinner", "body": body}

    # --- the owner ------------------------------------------------------------------------

    def browser(
        self, method: str, path: str, body: dict[str, Any] | None = None, **how: Any
    ) -> Response:
        return call(self.viewer, self.token, method, path, body, **how)

    def needs_you(self) -> list[dict[str, Any]]:
        reply = self.browser("GET", "/api/owner")
        assert reply.status == 200, reply.body
        return list(reply.body["cards"])

    # --- what reached the world -----------------------------------------------------------

    def sent(self) -> list[tuple[str, ...]]:
        """The recipients of every message handed to a mail server."""
        return [tuple(s.recipients) for s in self.fake.world.submissions]

    def applied(self) -> list[str]:
        """Every write the fake provider applied, by kind."""
        return [r.intent_kind.value for r in self.fake.dispatch_log if r.applied]


@pytest.fixture
def safe(tmp_path: Path) -> Iterator[Safe]:
    with closing(Safe(tmp_path / "data")) as made:
        yield made
