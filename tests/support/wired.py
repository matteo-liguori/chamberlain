"""One real wired app on a manual clock: the call, session and row bookkeeping the rigs share."""

from collections.abc import Iterator
from pathlib import Path
from typing import Any

from chamberlain.app.context import Context, SourceRouter
from chamberlain.app.core import App
from chamberlain.ports.clock import ManualClock
from chamberlain.wiring.app import build_app


def call_json(app: App, tool: str, **request: Any) -> dict[str, Any]:
    """A call that must succeed; returns its `data`."""
    reply = app.call(tool, request).model_dump(mode="json", exclude_none=True)
    assert reply["ok"], reply.get("error")
    data: dict[str, Any] = reply["data"]
    return data


def closed_after[W: "Wired"](made: W) -> Iterator[W]:
    """A fixture's body: hand the rig to the test, then close its app."""
    try:
        yield made
    finally:
        made.app.close()


class Wired:
    """The app built over `sources` and `clock`, and the session it calls under."""

    def __init__(
        self,
        root: Path,
        *,
        clock: ManualClock | None = None,
        sources: SourceRouter | None = None,
        **build: Any,
    ) -> None:
        self.root = root
        self.clock = clock or ManualClock()
        self.app: App = build_app(root, clock=self.clock, sources=sources, **build)
        self.session: str | None = None

    @property
    def ctx(self) -> Context:
        return self.app.context

    def call(self, tool: str, **request: Any) -> dict[str, Any]:
        if self.session is not None and "session" not in request:
            request["session"] = self.session
        reply = self.app.call(tool, request)
        return reply.model_dump(mode="json", exclude_none=True)

    def ok(self, tool: str, **request: Any) -> dict[str, Any]:
        reply = self.call(tool, **request)
        assert reply["ok"], reply.get("error")
        data: dict[str, Any] = reply["data"]
        return data

    def start(self, **request: Any) -> dict[str, Any]:
        data = self.ok("start", agent="test", **request)
        self.session = data["session"]
        return data

    def rows(self, sql: str, *params: object) -> list[Any]:
        return list(self.ctx.db.execute(sql, params))

    def close(self) -> None:
        self.app.close()
