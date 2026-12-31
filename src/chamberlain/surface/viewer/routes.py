"""What every viewer API handler receives, and the table rows that point at them.

The table itself is `ViewerApp._routes` in `app.py`: the one index of the viewer's API. A row says
which method and path it answers, which handler runs, and, when it differs from the usual, how
large its body may be and which content types it accepts. The shared rules (the gate, the body
limit, error replies, the security headers) are applied once, by `ViewerApp`'s dispatch.

Every handler has one shape: `handler(request) -> dict`, returning the JSON reply. A refusal is a
`ChamberlainError` the dispatch turns into the reply.
"""

import json
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from functools import cached_property
from typing import Any

from chamberlain.app.context import Context
from chamberlain.domain.handles import HandleKind, handle_pattern
from chamberlain.schema.errors import ChamberlainError, ErrorCode
from chamberlain.surface.viewer.gate import JSON_TYPES
from chamberlain.writes.models import WritePolicy

CARD = handle_pattern(HandleKind.CARD)
ACTION = handle_pattern(HandleKind.ACTION)
GRANT = handle_pattern(HandleKind.GRANT)
MESSAGE = handle_pattern(HandleKind.MESSAGE)
LOCAL_EVENT = r"local_[a-z0-9]{8,32}"
MAX_BODY = 64 * 1024


def body_length(environ: Mapping[str, Any], maximum: int, too_large: str) -> int:
    """The declared body size, refused before any of it is read."""
    text = str(environ.get("CONTENT_LENGTH") or 0)
    if not text.isdecimal():
        raise ChamberlainError(ErrorCode.REQUEST_INVALID, "The declared length is not a number.")
    if len(text) > 15 or int(text) > maximum:
        raise ChamberlainError(ErrorCode.REQUEST_TOO_LARGE, too_large)
    return int(text)


def json_body(body: bytes) -> dict[str, Any]:
    if not body:
        return {}
    try:
        data: object = json.loads(body)
    except ValueError:
        raise ChamberlainError(ErrorCode.REQUEST_INVALID, "The body is not JSON.") from None
    if not isinstance(data, dict):
        raise ChamberlainError(ErrorCode.REQUEST_INVALID, "The body is not an object.")
    return {str(key): value for key, value in data.items()}  # pyright: ignore[reportUnknownVariableType, reportUnknownArgumentType]


@dataclass
class Request:
    """One API request: what the handler may read of it. The store opens only if `ctx` is used."""

    match: re.Match[str]
    """The matched path; its named groups are the handles in the URL."""
    query: dict[str, list[str]]
    environ: Mapping[str, Any]
    body: bytes
    zone: str
    policy: WritePolicy | None
    context: Callable[[], Context]
    device: str | None = None
    """The name of the paired device the request came from; None for the PC's own viewer."""

    @cached_property
    def ctx(self) -> Context:
        return self.context()

    @cached_property
    def json(self) -> dict[str, Any]:
        """The JSON object body (empty when there is none); a bad body is a ChamberlainError."""
        return json_body(self.body)

    def arg(self, name: str, default: str | None = None) -> str | None:
        """The first value of a query parameter."""
        return (self.query.get(name) or [default])[0]

    def count(self, name: str, default: int) -> int:
        """A small whole-number query parameter."""
        text = self.arg(name, str(default)) or str(default)
        if not text.isdigit() or len(text) > 3:
            raise ChamberlainError(
                ErrorCode.REQUEST_INVALID, f"{name} is a whole number.", field=name
            )
        return int(text)


Handler = Callable[[Request], dict[str, Any]]


@dataclass(frozen=True)
class Route:
    method: str
    pattern: re.Pattern[str]
    handler: Handler
    body_limit: int | None
    """The most a POST body may declare; None when the handler reads the stream itself."""
    body_types: frozenset[str]
    """The Content-Type values the gate accepts on a POST."""
    needs_key: bool = True
    """False only for pairing, which a device with no key yet makes: its one-time code is the
    credential."""


def route(
    method: str,
    pattern: str,
    handler: Handler,
    *,
    body_limit: int | None = MAX_BODY,
    body_types: frozenset[str] = JSON_TYPES,
    needs_key: bool = True,
) -> Route:
    """One row of the table. `pattern` must match the whole path; named groups reach the handler."""
    return Route(method, re.compile(pattern), handler, body_limit, body_types, needs_key)


def find(routes: list[Route], method: str, path: str) -> tuple[Route, re.Match[str]] | None:
    for candidate in routes:
        if candidate.method == method and (match := candidate.pattern.fullmatch(path)):
            return candidate, match
    return None
