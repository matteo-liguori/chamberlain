"""Calendar reads in a rehearsal: real events with confirmed local changes overlaid."""

import sqlite3
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime

from chamberlain.domain.calendar import (
    CalendarEvent,
    CalendarQuery,
    EventStatus,
    Participant,
    Recurrence,
    Response,
    matches_window,
)
from chamberlain.domain.capabilities import CapabilitySet, SourceHealth
from chamberlain.domain.intents import (
    CalendarCreate,
    CalendarDelete,
    CalendarIntent,
    CalendarRespond,
    CalendarUpdate,
)
from chamberlain.domain.operations import DispatchResult, Prepared, ReconcileResult
from chamberlain.domain.recurrence import (
    expand,
    instance_locator,
    occurrence_id,
    parse_occurrence_id,
    split_locator,
)
from chamberlain.ports.calendar import CalendarPort
from chamberlain.ports.page import Gap, Page
from chamberlain.schema.errors import ChamberlainError, ErrorCode
from chamberlain.writes.rehearsal_projection import (
    Change,
    history,
    merged_page,
    missing,
    no_provider_write,
)


def _calendar_locator(change: Change) -> str | None:
    match change.intent:
        case CalendarCreate():
            return change.receipt.locator or change.synthetic_locator
        case (
            CalendarUpdate(event_ref=event)
            | CalendarDelete(event_ref=event)
            | CalendarRespond(event_ref=event)
        ):
            return change.refs[event]
        case _:
            return None


def _replay(
    locator: str, changes: list[Change], baseline: Callable[[], CalendarEvent]
) -> CalendarEvent:
    event = None if isinstance(changes[0].intent, CalendarCreate) else baseline()
    for change in changes:
        intent = change.intent
        etag = f"rehearsal:{change.operation}"
        if isinstance(intent, CalendarCreate):
            event = CalendarEvent(
                source=intent.source,
                locator=locator,
                uid=intent.uid or change.synthetic_locator,
                etag=etag,
                status=EventStatus.CONFIRMED,
                fields=intent.event,
                updated=change.at,
                participants=tuple(
                    Participant(address=address) for address in intent.event.attendees
                ),
                series_locator=locator if intent.event.recurrence is not None else None,
            )
            continue
        assert event is not None
        event = event.model_copy(update={"etag": etag, "updated": change.at})
        if isinstance(intent, CalendarUpdate):
            rule = (
                None if event.is_occurrence else intent.event.recurrence or event.fields.recurrence
            )
            fields = intent.event.model_copy(
                update={
                    "recurrence": rule,
                    "visibility": intent.event.visibility or event.fields.visibility,
                }
            )
            before = {participant.address: participant for participant in event.participants}
            event = event.model_copy(
                update={
                    "fields": fields,
                    "series_locator": event.series_locator
                    or (locator if rule is not None else None),
                    "participants": tuple(
                        before.get(address) or Participant(address=address)
                        for address in fields.attendees
                    ),
                }
            )
        elif isinstance(intent, CalendarRespond):
            event = event.model_copy(update={"my_response": Response(intent.response)})
        elif isinstance(intent, CalendarDelete):
            event = event.model_copy(update={"status": EventStatus.CANCELLED})
    assert event is not None
    return event


def _slots(event: CalendarEvent, start: datetime, end: datetime) -> list[tuple[datetime, datetime]]:
    fields = event.fields
    if fields.recurrence is None:
        return []
    return expand(
        fields.recurrence,
        fields.start,
        fields.end,
        all_day=fields.all_day,
        window_start=start,
        window_end=end,
    )


def _occurrence(event: CalendarEvent, start: datetime, end: datetime) -> CalendarEvent:
    locator = instance_locator(event.locator, occurrence_id(start, all_day=event.fields.all_day))
    return event.model_copy(
        update={
            "locator": locator,
            "series_locator": event.locator,
            "fields": event.fields.model_copy(
                update={"start": start, "end": end, "recurrence": None}
            ),
        }
    )


def _schedule(event: CalendarEvent) -> tuple[datetime, datetime, bool, Recurrence | None]:
    fields = event.fields
    return fields.start, fields.end, fields.all_day, fields.recurrence


@dataclass(frozen=True)
class _ProviderSeries:
    before: CalendarEvent
    after: CalendarEvent

    @property
    def timing_unverified(self) -> bool:
        return self.after.fields.recurrence is None and _schedule(self.before) != _schedule(
            self.after
        )

    def occurrence(self, event: CalendarEvent) -> CalendarEvent:
        """Overlay inherited metadata while retaining provider dates and detached overrides."""
        inherited = {
            key: getattr(self.after.fields, key)
            for key in ("title", "location", "description", "visibility", "attendees")
            if getattr(event.fields, key) == getattr(self.before.fields, key)
            and getattr(self.before.fields, key) != getattr(self.after.fields, key)
        }
        fields = event.fields.model_copy(update=inherited)
        participants = {participant.address: participant for participant in event.participants}
        return event.model_copy(
            update={
                "fields": fields,
                "participants": tuple(
                    participants.get(address) or Participant(address=address)
                    for address in fields.attendees
                )
                if "attendees" in inherited
                else event.participants,
                "status": EventStatus.CANCELLED
                if self.after.status is EventStatus.CANCELLED
                else event.status,
                "etag": self.after.etag,
                "updated": max(event.updated, self.after.updated),
                "my_response": (
                    self.after.my_response
                    if event.my_response == self.before.my_response
                    else event.my_response
                ),
            }
        )


@dataclass(frozen=True)
class RehearsalCalendar:
    real: CalendarPort
    db: sqlite3.Connection

    def capabilities(self, source: str) -> CapabilitySet:
        return self.real.capabilities(source)

    def health(self, source: str) -> SourceHealth:
        return self.real.health(source)

    def _changes(self, source: str) -> dict[str, list[Change]]:
        projected: dict[str, list[Change]] = {}
        for change in history(self.db, source):
            if (locator := _calendar_locator(change)) is not None:
                projected.setdefault(locator, []).append(change)
        return projected

    def _provider_series(
        self, source: str, event: CalendarEvent, track: list[Change]
    ) -> _ProviderSeries | None:
        if not event.is_series or isinstance(track[0].intent, CalendarCreate):
            return None
        original = self.real.read(source, event.locator)
        # When timing is unchanged, preserve detached provider occurrences even
        # for a plain rule. An opaque rule with changed timing can only show
        # baseline dates, with a coverage gap in the collection.
        if event.fields.recurrence is None or _schedule(original) == _schedule(event):
            return _ProviderSeries(original, event)
        return None

    def _provider_occurrence(
        self, source: str, event: CalendarEvent, changes: dict[str, list[Change]]
    ) -> CalendarEvent:
        series = event.series_locator
        if not event.is_occurrence or series is None or series not in changes:
            return event
        current = self._current(source, series, changes)
        if provider := self._provider_series(source, current, changes[series]):
            return provider.occurrence(event)
        raise ChamberlainError(
            ErrorCode.REQUEST_UNKNOWN_HANDLE,
            "The rehearsal cannot locate this provider occurrence after changing its schedule.",
            fix="List the rehearsal calendar again for the projected dates.",
        )

    def _current(
        self,
        source: str,
        locator: str,
        changes: dict[str, list[Change]],
    ) -> CalendarEvent:
        base, occurrence = split_locator(locator)

        def baseline() -> CalendarEvent:
            if occurrence is None or base not in changes:
                event = self.real.read(source, locator)
                return self._provider_occurrence(source, event, changes)
            series = self._current(source, base, changes)
            if provider := self._provider_series(source, series, changes[base]):
                return provider.occurrence(self.real.read(source, locator))
            parsed = parse_occurrence_id(occurrence)
            if parsed is not None:
                original, _ = parsed
                for start, end in _slots(series, original, original):
                    if occurrence_id(start, all_day=series.fields.all_day) == occurrence:
                        return _occurrence(series, start, end)
            raise missing("event")

        track = changes.get(locator)
        return baseline() if track is None else _replay(locator, track, baseline)

    def read(self, source: str, locator: str) -> CalendarEvent:
        return self._current(source, locator, self._changes(source))

    def events(
        self, source: str, query: CalendarQuery, cursor: str | None = None
    ) -> Page[CalendarEvent]:
        changes = self._changes(source)
        if not changes:
            return self.real.events(source, query, cursor)
        projected: dict[str, CalendarEvent] = {}
        retained: dict[str, _ProviderSeries] = {}
        reexpanded_provider_series = False
        for locator in changes:
            try:
                event = self._current(source, locator, changes)
            except ChamberlainError as error:
                if error.code is not ErrorCode.REQUEST_UNKNOWN_HANDLE:
                    raise
                continue
            if provider := self._provider_series(source, event, changes[locator]):
                retained[event.locator] = provider
            elif event.is_series:
                # A plain RRULE cannot describe existing provider exceptions. The
                # generated dates are useful, but are not a complete readback of a
                # provider series after changing its schedule.
                if not isinstance(changes[locator][0].intent, CalendarCreate) and (
                    event.status is not EventStatus.CANCELLED or query.include_cancelled
                ):
                    reexpanded_provider_series = True
                for start, end in _slots(event, query.start, query.end):
                    occurrence = _occurrence(event, start, end)
                    if occurrence.locator not in changes:
                        projected[occurrence.locator] = occurrence
            else:
                projected[event.locator] = event
        revision = max(entries[-1].sequence for entries in changes.values())
        provider_query = query.model_copy(update={"text": None}) if retained else query

        def fetch(after: str | None) -> Page[CalendarEvent]:
            page = self.real.events(source, provider_query, after)
            if not retained:
                return page
            items: list[CalendarEvent] = []
            for item in page.items:
                provider = retained.get(item.series_locator or "")
                current = (
                    provider.occurrence(item)
                    if provider is not None and item.is_occurrence
                    else item
                )
                if matches_window(query, current.fields, current.status):
                    items.append(current)
            return page.model_copy(update={"items": tuple(items)})

        merged = merged_page(
            Page[CalendarEvent],
            source,
            query,
            cursor,
            query.limit,
            revision,
            [
                event
                for event in projected.values()
                if matches_window(query, event.fields, event.status)
            ],
            fetch,
            lambda item: (
                item.locator in changes
                or (item.series_locator in changes and item.series_locator not in retained)
            ),
            lambda item: (item.fields.start, item.locator),
        )

        if any(provider.timing_unverified for provider in retained.values()):
            reason = "The rehearsal could not project new dates for a provider-specific series."
        elif reexpanded_provider_series:
            reason = (
                "Projected dates may omit provider exceptions after changing a series schedule."
            )
        else:
            return merged
        gap = Gap(source=source, reason=reason)
        return merged.model_copy(update={"complete": False, "gaps": (*merged.gaps, gap)})

    def prepare(self, intent: CalendarIntent, refs: Mapping[str, str]) -> Prepared:
        if isinstance(intent, CalendarCreate):
            return self.real.prepare(intent, refs)
        locator = refs[intent.event_ref]
        changes = self._changes(intent.source)
        base, _ = split_locator(locator)
        if not changes:
            return self.real.prepare(intent, refs)
        if locator in changes or base in changes:
            event = self._current(intent.source, locator, changes)
        else:
            original = self.real.read(intent.source, locator)
            event = self._provider_occurrence(intent.source, original, changes)
            if event is original:
                return self.real.prepare(intent, refs)
        if event.etag != intent.expected_etag or event.status is EventStatus.CANCELLED:
            raise ChamberlainError(ErrorCode.REMOTE_CHANGED, "The event changed since it was read.")
        return Prepared(source=intent.source, intent_kind=intent.kind)

    def dispatch(self, prepared: Prepared, key: str) -> DispatchResult:
        raise no_provider_write()

    def reconcile(self, prepared: Prepared, key: str) -> ReconcileResult:
        raise no_provider_write()
