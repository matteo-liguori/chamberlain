"""A real wired app over the fake provider and a manual clock, for the runs tests."""

from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from chamberlain.app.context import SourceRouter
from chamberlain.connectors.fake import FakeProvider
from chamberlain.ports.clock import ManualClock
from support.wired import Wired

MAIL = "mail:test"


class Rig(Wired):
    def __init__(self, root: Path) -> None:
        clock = ManualClock(datetime(2026, 1, 5, 6, 0, tzinfo=UTC))
        self.fake = FakeProvider(clock)
        self.fake.mail.add_source(MAIL)
        super().__init__(root, clock=clock, sources=SourceRouter(mail={MAIL: self.fake.mail}))

    def start(self, **request: Any) -> dict[str, Any]:
        reply = self.call("start", agent="test", **request)
        if reply["ok"]:
            self.session = reply["data"]["session"]
        return reply
