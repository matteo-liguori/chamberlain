"""The real wired app behind a `ViewerApp`, called with WSGI environs and no sockets."""

from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from chamberlain.app.context import Context, SourceRouter
from chamberlain.domain.grants import StandingScope
from chamberlain.domain.intents import IntentKind, MailSend
from chamberlain.ports.clock import ManualClock
from chamberlain.safety.approvals import create_token
from chamberlain.surface.viewer.app import ViewerApp
from chamberlain.writes.core import Engine
from chamberlain.writes.models import Proposal, WritePolicy
from chamberlain_dev.fakes import FakeProvider
from support.wired import Wired
from support.wsgi import ORIGIN, Response, call

MAIL = "mail:test"
CALENDAR = "calendar:test"


class Rig:
    def __init__(self, root: Path) -> None:
        clock = ManualClock(datetime(2026, 1, 5, 9, 0, tzinfo=UTC))
        self.fake = FakeProvider(clock)
        self.fake.mail.add_source(MAIL)
        self.fake.calendar.add_source(CALENDAR)
        self.policy = WritePolicy()
        sources = SourceRouter(mail={MAIL: self.fake.mail}, calendar={CALENDAR: self.fake.calendar})
        self.wired = Wired(root, clock=clock, sources=sources)
        self.app = self.wired.app
        self.clock = clock
        self.rows = self.wired.rows
        self.close = self.wired.close
        self.token = create_token(root)
        self.viewer = self.serve(policy=self.policy)

    @property
    def ctx(self) -> Context:
        return self.wired.ctx

    def serve(self, context: Callable[[], Context] | None = None, **options: Any) -> ViewerApp:
        """A viewer on this rig's token and origin, which `call` then reaches."""
        self.viewer = ViewerApp(
            context or (lambda: self.app.context), token=self.token, origin=ORIGIN, **options
        )
        return self.viewer

    def engine(self) -> Engine:
        return Engine(self.app.context, self.policy)

    def proposal(self, to: str = "stranger@example.org", subject: str = "Hello") -> Proposal:
        made = self.engine().propose_intent(
            MailSend(source=MAIL, to=(to,), subject=subject, body="The exact body text.")
        )
        assert made.grant is not None
        return made

    def propose_friend(self) -> Proposal:
        """Ask for a standing permission to send to one friend."""
        return self.engine().propose_standing(
            StandingScope(
                source=MAIL,
                intent_kinds=frozenset({IntentKind.MAIL_SEND}),
                title="Send to a friend",
                recipients=frozenset({"b@example.org"}),
                max_per_day=3,
            )
        )

    def call(
        self, method: str, path: str, body: dict[str, Any] | None = None, **options: Any
    ) -> Response:
        """One request through the WSGI app; returns status and decoded JSON body."""
        reply = call(self.viewer, self.token, method, path, body, **options)
        self.last_headers, self.last_bytes = reply.headers, reply.raw
        return reply


def get(rig: Rig, path: str) -> dict[str, Any]:
    """The body of a GET that must succeed."""
    reply = rig.call("GET", path)
    assert reply.status == 200, reply.body
    return reply.body
