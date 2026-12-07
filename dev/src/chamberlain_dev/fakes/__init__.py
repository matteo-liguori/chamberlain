"""The fake provider: in-memory mail, calendar and contacts with fault switches.

The reference implementation of the ports and the thing every track tests
against.     fake = FakeProvider()
    fake.mail.add_source("mail:work")
    fake.arm(Fault.LOSE_RESPONSE_AFTER_APPLY)
"""

from chamberlain.ports.clock import ManualClock
from chamberlain_dev.fakes.calendar import FakeCalendar
from chamberlain_dev.fakes.contacts import FakeContacts
from chamberlain_dev.fakes.mail import FakeMail
from chamberlain_dev.fakes.world import DispatchRecord, FakeWorld, Fault

__all__ = [
    "DispatchRecord",
    "FakeCalendar",
    "FakeContacts",
    "FakeMail",
    "FakeProvider",
    "FakeWorld",
    "Fault",
]


class FakeProvider:
    """One fake world with its three ports."""

    def __init__(
        self,
        clock: ManualClock | None = None,
        *,
        deadline_seconds: int = 30,
        send_absence_provable: bool = False,
    ) -> None:
        self.clock = clock or ManualClock()
        self.world = FakeWorld(self.clock, deadline_seconds=deadline_seconds)
        self.mail = FakeMail(self.world, send_absence_provable=send_absence_provable)
        self.calendar = FakeCalendar(self.world)
        self.contacts = FakeContacts(self.world)

    def arm(self, fault: Fault, times: int = 1) -> None:
        self.world.arm(fault, times)

    def disarm(self, fault: Fault | None = None) -> None:
        self.world.disarm(fault)

    def restart(self) -> None:
        self.world.restart()

    @property
    def dispatch_log(self) -> list[DispatchRecord]:
        return self.world.dispatch_log

    def dispatch_count(self, key: str) -> int:
        """How many times `dispatch` was called with this key (must be at most 1)."""
        return len([record for record in self.world.dispatch_log if record.key == key])
