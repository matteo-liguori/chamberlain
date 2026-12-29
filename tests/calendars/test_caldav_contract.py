"""CalDAV connector against a real Radicale server (CalendarPortContract)."""

import base64

import pytest
from cal_radicale import PASSWORD, USER, RadicaleServer
from cal_rigs import CALDAV_ADDRESS, CalDavRig, FaultyTransport

from chamberlain.connectors.caldav.calendar import CalDavCalendar
from chamberlain.connectors.caldav.config import CalDavBinding
from chamberlain.connectors.calendar_support.http import UrllibTransport
from chamberlain.ports.clock import ManualClock
from support.calendar_contract import CalendarPortContract
from support.rigs import CalendarRig


def build(
    server: RadicaleServer, clock: ManualClock
) -> tuple[CalDavCalendar, FaultyTransport, str]:
    collection = server.new_calendar()
    transport = FaultyTransport(UrllibTransport())
    config = {
        "calendar:test": CalDavBinding(
            url=collection, username=USER, credential="test", address=CALDAV_ADDRESS
        )
    }
    port = CalDavCalendar(config, lambda binding: PASSWORD, clock, transport)
    return port, transport, collection


def basic() -> str:
    return "Basic " + base64.b64encode(f"{USER}:{PASSWORD}".encode()).decode()


def caldav_world(server: RadicaleServer) -> tuple[CalDavCalendar, CalDavRig]:
    """The connector over its own new calendar, and the rig that looks behind it."""
    clock = ManualClock()
    port, transport, collection = build(server, clock)
    return port, CalDavRig(port, transport, clock, collection, basic())


class TestCalDavContract(CalendarPortContract):
    @pytest.fixture
    def rig(self, radicale: RadicaleServer) -> CalendarRig:
        clock = ManualClock()
        port, transport, collection = build(radicale, clock)
        return CalDavRig(port, transport, clock, collection, basic())

    def test_p23_a_series_repeats_on_its_own_clock(self, rig: CalendarRig) -> None:
        """Written with TZID and read back as the same zone and first date. Radicale's own
        expansion of the other dates ignores the clock change, so the hour of each date is
        checked live (iCloud), not here."""
        first, found = self._london_series(rig)
        series = found[0].series_locator
        assert series is not None
        master = rig.port.read(rig.source, series)
        assert master.fields.start == first
        assert master.fields.recurrence is not None
        assert master.fields.recurrence.zone == "Europe/London"
