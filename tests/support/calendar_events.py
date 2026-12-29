"""One synthetic event and the calendar steps the connector tests share."""

from datetime import UTC, datetime, timedelta
from typing import Literal

import pytest

from chamberlain.domain.calendar import CalendarQuery, EventFields
from chamberlain.domain.handles import HandleKind, ref_handle
from chamberlain.domain.intents import (
    CalendarCreate,
    CalendarDelete,
    CalendarRespond,
    CalendarUpdate,
)
from chamberlain.domain.operations import (
    DispatchOutcome,
    Prepared,
    ProviderReceipt,
    ReconcileStatus,
)
from chamberlain.ports.calendar import CalendarPort
from chamberlain.schema.errors import ChamberlainError

SOURCE = "calendar:test"
START = datetime(2027, 3, 1, 10, 0, tzinfo=UTC)


def fields(title: str = "Event", **extra: object) -> EventFields:
    return EventFields.model_validate(
        {"title": title, "start": START, "end": START + timedelta(minutes=30)} | extra
    )


def window(days: int = 30) -> CalendarQuery:
    return CalendarQuery(start=START - timedelta(days=2), end=START + timedelta(days=days))


def prepare_edit(
    port: CalendarPort,
    locator: str,
    etag: str,
    event: EventFields,
    scope: Literal["occurrence", "series"] | None = None,
) -> Prepared:
    handle = ref_handle(HandleKind.CALENDAR_EVENT, SOURCE, locator)
    intent = CalendarUpdate(
        source=SOURCE, event_ref=handle, expected_etag=etag, event=event, scope=scope
    )
    return port.prepare(intent, {handle: locator})


def prepare_answer(
    port: CalendarPort,
    source: str,
    locator: str,
    organiser: str,
    response: Literal["accepted", "tentative", "declined"],
    *,
    expected_etag: str | None = None,
) -> Prepared:
    handle = ref_handle(HandleKind.CALENDAR_EVENT, source, locator)
    intent = CalendarRespond(
        source=source,
        event_ref=handle,
        expected_etag=expected_etag
        if expected_etag is not None
        else port.read(source, locator).etag,
        response=response,
        organiser=organiser,
    )
    return port.prepare(intent, {handle: locator})


def refused_changes(
    port: CalendarPort, locator: str, etag: str, event: EventFields
) -> list[ChamberlainError]:
    """Why preparing a delete and then an update of the event are each refused."""
    handle = ref_handle(HandleKind.CALENDAR_EVENT, SOURCE, locator)
    refusals: list[ChamberlainError] = []
    for intent in (
        CalendarDelete(source=SOURCE, event_ref=handle, expected_etag=etag),
        CalendarUpdate(source=SOURCE, event_ref=handle, expected_etag=etag, event=event),
    ):
        with pytest.raises(ChamberlainError) as raised:
            port.prepare(intent, {handle: locator})
        refusals.append(raised.value)
    return refusals


def create_invitation(port: CalendarPort, uid: str, event: EventFields) -> tuple[Prepared, str]:
    """Create an event with guests; what was prepared and where it landed."""
    prepared = port.prepare(CalendarCreate(source=SOURCE, event=event, uid=uid), {})
    result = port.dispatch(prepared, "k-" + uid)
    assert result.outcome is DispatchOutcome.APPLIED, result.detail
    assert result.receipt is not None
    assert result.receipt.locator is not None
    return prepared, result.receipt.locator


def unknown_then_found(port: CalendarPort, prepared: Prepared) -> ProviderReceipt:
    """A write whose answer is lost: unknown, until reconcile reads it back."""
    assert port.dispatch(prepared, "k").outcome is DispatchOutcome.UNKNOWN
    settled = port.reconcile(prepared, "k")
    assert settled.status is ReconcileStatus.PRESENT
    assert settled.receipt
    return settled.receipt
