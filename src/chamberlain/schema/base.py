"""Base model, shared field types and the tool names."""

import re
from datetime import UTC, datetime
from enum import StrEnum
from typing import Annotated, Literal, get_args

from pydantic import AfterValidator, AwareDatetime, BaseModel, ConfigDict, StringConstraints

HANDLE_PREFIXES: tuple[str, ...] = (
    "card",
    "act",
    "note",
    "evd",
    "art",
    "grant",
    "op",
    "evt",
    "ses",
    "run",
    "msg",
    "cev",
    "con",
    "fct",
)
_TOKEN = r"_[a-z0-9]{8,32}$"


def handle_pattern(*prefixes: str) -> str:
    """Regular expression matching a handle with one of the given prefixes."""
    return "^(" + "|".join(prefixes) + ")" + _TOKEN


def handle_prefixes(pattern: str) -> list[str]:
    """The prefixes a `handle_pattern` allows; empty for any other pattern."""
    found = re.fullmatch(r"\^\(([a-z|]+)\)" + re.escape(_TOKEN), pattern)
    return found[1].split("|") if found else []


class Model(BaseModel):
    """Closed, immutable base for every exchanged shape (T-4)."""

    model_config = ConfigDict(extra="forbid", frozen=True)


def _to_utc_seconds(value: datetime) -> datetime:
    return value.astimezone(UTC).replace(microsecond=0)


Timestamp = Annotated[AwareDatetime, AfterValidator(_to_utc_seconds)]
"""UTC, second precision (D-7)."""

FileName = Annotated[str, StringConstraints(min_length=1, max_length=200, pattern=r"^[^\\/\r\n]+$")]
DispatchToken = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{32}$")]
Handle = Annotated[str, StringConstraints(pattern=handle_pattern(*HANDLE_PREFIXES))]
CardHandle = Annotated[str, StringConstraints(pattern=handle_pattern("card"))]
ActionHandle = Annotated[str, StringConstraints(pattern=handle_pattern("act"))]
NoteHandle = Annotated[str, StringConstraints(pattern=handle_pattern("note"))]
EvidenceHandle = Annotated[str, StringConstraints(pattern=handle_pattern("evd"))]
ArtifactHandle = Annotated[str, StringConstraints(pattern=handle_pattern("art"))]
GrantHandle = Annotated[str, StringConstraints(pattern=handle_pattern("grant"))]
OperationHandle = Annotated[str, StringConstraints(pattern=handle_pattern("op"))]
EventHandle = Annotated[str, StringConstraints(pattern=handle_pattern("evt"))]
SessionHandle = Annotated[str, StringConstraints(pattern=handle_pattern("ses"))]
MessageHandle = Annotated[str, StringConstraints(pattern=handle_pattern("msg"))]
CalendarEventHandle = Annotated[str, StringConstraints(pattern=handle_pattern("cev"))]
ContactHandle = Annotated[str, StringConstraints(pattern=handle_pattern("con"))]
RunHandle = Annotated[str, StringConstraints(pattern=handle_pattern("run"))]

Role = Literal["mail", "calendar", "contacts"]
ROLES: tuple[Role, ...] = get_args(Role)
"""The kinds of source; a source id starts with its role (`mail:home`). The id patterns, the
port a source routes to and the status the agent sees read this. A new role also needs a
migration for the `sources.kind` CHECK, its connectors in `KINDS`, a port in
`SourceRouter`, a `find` scope, and its own items in `CardService.link` if cards link to them."""

_SOURCE = rf"({'|'.join(ROLES)}):[a-z0-9-]{{1,32}}"
SOURCE_ID_PATTERN = rf"^{_SOURCE}$"
SourceId = Annotated[str, StringConstraints(pattern=SOURCE_ID_PATTERN)]

OUTSIDE_SOURCE = "outside:owner"
"""The fixed source of an outside action (04-writes W-44). No connector stands behind it."""
WRITE_SOURCE_PATTERN = rf"^({_SOURCE}|{OUTSIDE_SOURCE})$"
WriteSourceId = Annotated[str, StringConstraints(pattern=WRITE_SOURCE_PATTERN)]
"""A source a write or a grant may name: a configured source, or the outside source."""


def role_of(source: str) -> Role:
    """The role a source id starts with."""
    role = source.partition(":")[0]
    if role not in ROLES:
        raise ValueError(f"not a source id: {source!r}")
    return role


Sha256 = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$")]
EmailAddress = Annotated[
    str,
    StringConstraints(pattern=r"^[^\s<>@,;]+@[^\s<>@,;]+\.[^\s<>@,;]+$", to_lower=True),
]
"""A bare address, lower-cased (D-15)."""


class ToolName(StrEnum):
    """The twelve agent-facing tools (T-2)."""

    START = "start"
    NEXT = "next"
    GUIDE = "guide"
    FIND = "find"
    OPEN = "open"
    KEEP = "keep"
    FORGET = "forget"
    CARD = "card"
    PROPOSE = "propose"
    DO = "do"
    RECONCILE = "reconcile"
    DOCTOR = "doctor"
