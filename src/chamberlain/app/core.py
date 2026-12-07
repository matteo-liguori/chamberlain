"""The one entry point both surfaces call.

Shared file.
"""

import logging
import time
from collections.abc import Callable, Mapping
from dataclasses import replace
from typing import Any

from chamberlain.app.context import Context, Handler, Hooks, SyncBudget
from chamberlain.dataroot import RehearsalInfo, rehearsal_info
from chamberlain.limits import MAX_REPLY_CHARS
from chamberlain.schema.base import Model, ToolName
from chamberlain.schema.envelope import Reply, error_reply
from chamberlain.schema.errors import ChamberlainError, ErrorCode
from chamberlain.schema.registry import ToolSpec, check_next_step, get_tool, parse_request
from chamberlain.schema.safelog import log_failure
from chamberlain.schema.tools import ToolRequest
from chamberlain.store.db import transaction
from chamberlain.writes import tool_calls

log = logging.getLogger("chamberlain.app")


def _harness_fault() -> Reply[Model]:
    return error_reply(ChamberlainError(ErrorCode.INTERNAL_UNEXPECTED, "Harness fault."))


class App:
    """Validates, ticks, dispatches to a handler, decorates and bounds the reply."""

    def __init__(
        self,
        context: Context,
        handlers: Mapping[ToolName, Handler],
        hooks: Hooks | None = None,
        *,
        rehearsal: RehearsalInfo | None = None,
    ) -> None:
        self._context = context
        self._handlers = dict(handlers)
        self._hooks = hooks
        self._rehearsal = rehearsal

    @property
    def context(self) -> Context:
        """The shared context (no session): what the operator commands run against."""
        return self._context

    def close(self) -> None:
        """Close the store. The app is unusable afterwards."""
        self._context.db.close()

    def require_active(self) -> None:
        """Fail closed if a long-lived app's rehearsal has expired or been replaced."""
        if self._rehearsal is None:
            return
        ctx = self.context
        current = rehearsal_info(ctx.data_root, clock=ctx.clock)
        if current is None or current.id != self._rehearsal.id:
            raise ChamberlainError(
                ErrorCode.CONFIG_INVALID, "This rehearsal has been replaced. Reopen it to continue."
            )

    def call(self, tool: str, raw: Mapping[str, Any]) -> Reply[Model]:
        """Run one tool call and return the envelope. Never raises."""
        try:
            self.require_active()
        except ChamberlainError as error:
            return error_reply(error)
        except Exception:
            log_failure(log, "rehearsal validation failed")
            return _harness_fault()
        started = time.monotonic()  # a duration, not the current time
        spec: ToolSpec | None = None
        on_reply: Callable[[], None] | None = None
        session = raw.get("session")
        session = session if isinstance(session, str) else None
        try:
            spec = get_tool(tool)
            request = parse_request(spec, dict(raw))
            session = request.session
            reply, on_reply, session = self._run(spec, request)
        except ChamberlainError as error:
            reply = error_reply(error)
        except Exception:
            log_failure(log, "unexpected failure in tool %s", tool)
            reply = _harness_fault()
        size = reply.size()
        reply = self._bounded(reply, size)
        if reply.ok and on_reply is not None:
            try:
                on_reply()
            except ChamberlainError as error:
                reply = error_reply(error)
            except Exception:
                log_failure(log, "recording delivery for %s failed", tool)
                reply = _harness_fault()
        self._record(spec, session, reply, size, started)
        return reply

    def _run(
        self, spec: ToolSpec, request: ToolRequest
    ) -> tuple[Reply[Model], Callable[[], None] | None, str | None]:
        if request.session is None and self._hooks is not None:
            named = self._hooks.resolve_session(self._context, request)
            if named is not None:
                request = request.model_copy(update={"session": named})
        if spec.needs_session and request.session is None:
            raise ChamberlainError(ErrorCode.SESSION_REQUIRED, "This tool needs a session.")
        ctx = replace(
            self._context, session=request.session, sync_budget=SyncBudget(), health_memo={}
        )
        on_reply = None
        try:
            if self._hooks is not None:
                self._hooks.guard(ctx, spec, request)
            handler = self._handlers.get(spec.name)
            if handler is None:
                raise ChamberlainError(
                    ErrorCode.TOOL_NOT_IMPLEMENTED, f"{spec.name.value} is not built yet."
                )
            self._tick(ctx)
            result = handler(ctx, request)
        except ChamberlainError as error:
            reply = error_reply(error)
        else:
            if not isinstance(result.data, spec.response):
                raise TypeError(f"{spec.name.value} handler returned {type(result.data).__name__}")
            for step in result.next:
                check_next_step(step)
            reply = Reply[Model](
                ok=True, data=result.data, coverage=result.coverage, next=result.next
            )
            on_reply = result.on_reply
        if self._hooks is not None:
            reply = self._hooks.decorate(ctx, spec, request, reply)
        return reply, on_reply, request.session

    def _tick(self, ctx: Context) -> None:
        """A tick never fails a tool call (A-7)."""
        if self._hooks is None:
            return
        try:
            self._hooks.tick(ctx)
        except Exception:
            log_failure(log, "tick failed")

    @staticmethod
    def _bounded(reply: Reply[Model], size: int) -> Reply[Model]:
        """Enforce the reply cap last (E-2)."""
        if size <= MAX_REPLY_CHARS:
            return reply
        log.error("reply of %d characters exceeds the cap", size)
        return error_reply(
            ChamberlainError(ErrorCode.REPLY_TOO_LARGE, "The reply was too large to return.")
        )

    def _record(
        self,
        spec: ToolSpec | None,
        session: str | None,
        reply: Reply[Model],
        size: int,
        started: float,
    ) -> None:
        """One `tool_calls` row per call: codes, sizes and guidance ids, never content."""
        error = None if reply.error is None else (reply.error.code.value, reply.error.field)
        try:
            with transaction(self._context.db):
                tool_calls.record(
                    self._context.db,
                    self._context.clock,
                    session=session,
                    tool="unknown" if spec is None else spec.name.value,
                    error=error,
                    reply_chars=size,
                    guidance=tuple(item.id for item in reply.guidance),
                    ms=round((time.monotonic() - started) * 1000),
                )
        except Exception:
            log_failure(log, "could not record the tool call")
