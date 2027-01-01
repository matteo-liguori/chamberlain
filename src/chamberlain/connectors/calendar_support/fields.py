"""Never-raising mapping from remote event values to `EventFields`.

A real calendar holds untitled,
oversized and odd events; reading one must not raise a validation error, so
values are clipped to the field limits instead.
"""

import re
from collections.abc import Iterable
from datetime import datetime
from typing import Literal

from chamberlain.domain.calendar import (
    EVENT_DESCRIPTION_MAX,
    EVENT_LOCATION_MAX,
    EVENT_TITLE_MAX,
    EventFields,
    EventStatus,
    Response,
)

UNTITLED = "(no title)"
_ADDRESS = re.compile(r"^[^\s<>@,;]+@[^\s<>@,;]+\.[^\s<>@,;]+$")


def event_status(text: str) -> EventStatus:
    try:
        return EventStatus(text)
    except ValueError:
        return EventStatus.CONFIRMED


def invite_response(text: str) -> Response:
    try:
        return Response(text)
    except ValueError:
        return Response.NEEDS_ACTION


def clean_addresses(values: Iterable[str]) -> tuple[str, ...]:
    """Lower-cased, valid, de-duplicated addresses in order."""
    seen: list[str] = []
    for value in values:
        address = value.strip().removeprefix("mailto:").removeprefix("MAILTO:").lower()
        if _ADDRESS.match(address) and address not in seen:
            seen.append(address)
    return tuple(seen)


def clean_one(value: str) -> str:
    """One address, cleaned as `clean_addresses` does, or an empty string if it is not one."""
    found = clean_addresses([value])
    return found[0] if found else ""


def attendees_match(
    actual: Iterable[str], wanted: Iterable[str], *, ignore: Iterable[str] = ()
) -> bool:
    """Every wanted attendee is on the event. Organisers and the owner's own entry never count."""
    skip = set(clean_addresses(ignore))
    have = set(clean_addresses(actual)) - skip
    return (
        set(clean_addresses(wanted)) - skip <= have and have <= set(clean_addresses(wanted)) | skip
    )


def clip_fields(
    *,
    title: str,
    start: datetime,
    end: datetime,
    all_day: bool = False,
    location: str = "",
    description: str = "",
    attendees: Iterable[str] = (),
    visibility: Literal["private"] | None = None,
) -> EventFields:
    return EventFields(
        title=(title.strip() or UNTITLED)[:EVENT_TITLE_MAX],
        start=start,
        end=max(start, end),
        all_day=all_day,
        location=location[:EVENT_LOCATION_MAX],
        description=description[:EVENT_DESCRIPTION_MAX],
        attendees=clean_addresses(attendees),
        visibility=visibility,
    )


def same_content(left: EventFields, right: EventFields) -> bool:
    """Compare the core fields of a write. Guests and recurrence are checked separately."""
    return (
        left.title == right.title
        and left.start == right.start
        and left.end == right.end
        and left.all_day == right.all_day
        and left.location == right.location
        and left.description == right.description
        and (right.visibility is None or left.visibility == right.visibility)
    )
