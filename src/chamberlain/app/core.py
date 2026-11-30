"""The one entry point both surfaces call.

Contract: docs/contracts/02-tools.md (T-3, T-5, T-16) and
docs/contracts/03-envelope-errors.md (E-1, E-2, E-14). Shared file.
"""

import logging
from collections.abc import Callable, Mapping
from dataclasses import replace
from typing import Any

from chamberlain.app.context import Context, Handler, Hooks, SyncBudget
from chamberlain.dataroot import RehearsalInfo, rehearsal_info
from chamberlain.domain.actors import agent_actor
from chamberlain.domain.canonical import sha256_text
from chamberlain.limits import MAX_REPLY_CHARS, SUMMARY_MAX
from chamberlain.schema.base import Model, ToolName
from chamberlain.schema.envelope import Reply, error_reply
from chamberlain.schema.errors import ChamberlainError, ErrorCode
from chamberlain.schema.registry import ToolSpec, check_next_step, get_tool, parse_request
from chamberlain.schema.safelog import log_failure
from chamberlain.schema.tools import ToolRequest
from chamberlain.store.db import transaction

log = logging.getLogger("chamberlain.app")


def _reply_size(reply: Reply[Model]) -> int:
    return len(reply.model_dump_json(exclude_none=True))


REPLY_SIZE_PATTERN = r"^[a-z]+: \S+ \((\d+) chars\)$"
"""The audit summary of a `tool.call` row; `app/metrics.py` parses the size from it."""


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
            return error_reply(ChamberlainError(ErrorCode.INTERNAL_UNEXPECTED, "Harness fault."))
        spec: ToolSpec | None = None
        on_reply: Callable[[], None] | None = None
        try:
            spec = get_tool(tool)
            request = parse_request(spec, dict(raw))
            reply, on_reply = self._run(spec, request)
        except ChamberlainError as error:
            reply = error_reply(error)
        except Exception:
            log_failure(log, "unexpected failure in tool %s", tool)
            reply = error_reply(ChamberlainError(ErrorCode.INTERNAL_UNEXPECTED, "Harness fault."))
        size = _reply_size(reply)
        reply = self._bounded(reply, size)
        if reply.ok and on_reply is not None:
            try:
                on_reply()
            except ChamberlainError as error:
                reply = error_reply(error)
            except Exception:
                log_failure(log, "recording delivery for %s failed", tool)
                reply = error_reply(
                    ChamberlainError(ErrorCode.INTERNAL_UNEXPECTED, "Harness fault.")
                )
        self._audit(spec, raw, reply, size)
        return reply

    def _run(
        self, spec: ToolSpec, request: ToolRequest
    ) -> tuple[Reply[Model], Callable[[], None] | None]:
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
        return reply, on_reply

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

    def _audit(
        self, spec: ToolSpec | None, raw: Mapping[str, Any], reply: Reply[Model], size: int
    ) -> None:
        """One `tool.call` row per call (G-23): hashes, codes and the reply size, never content.

        The size (before the cap) is what `doctor --metrics` reads for `largest_reply_chars_7d`.
        """
        name = spec.name.value if spec is not None else "unknown"
        outcome = "ok" if reply.error is None else reply.error.code.value
        session = raw.get("session")
        actor = agent_actor(session if isinstance(session, str) else None)
        try:
            with transaction(self._context.db):
                self._context.services.audit.append(
                    actor=actor[:SUMMARY_MAX],
                    kind="tool.call",
                    subject=None,
                    summary=f"{name}: {outcome} ({size} chars)",
                    payload_sha256=sha256_text(repr(sorted(raw.items(), key=lambda kv: kv[0]))),
                )
        except Exception:
            log_failure(log, "could not write the audit row for %s", name)
