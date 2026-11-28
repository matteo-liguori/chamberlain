"""The viewer's window onto the scheduled, app-owned Codex conversation."""

import json
from dataclasses import asdict
from datetime import date
from threading import Lock
from threading import Thread as Worker
from typing import Any, cast

from chamberlain.app.context import Context
from chamberlain.runs import dispatch_status
from chamberlain.runs.plan import report_zone
from chamberlain.schema.errors import ChamberlainError, ErrorCode
from chamberlain.surface.agent import app_server, rollout
from chamberlain.surface.agent.codex import Thread, validate_message
from chamberlain.surface.agent.days import DayChats
from chamberlain.surface.viewer.owner_api import link_title


class ChatAPI:
    def __init__(self, days: DayChats) -> None:
        self.days = days
        self._lock = Lock()
        self._fallback: dict[str, str] = {}

    def read(self, ctx: Context, raw_day: str | None, raw_offset: str | None) -> dict[str, Any]:
        timezone = report_zone(ctx)
        today = ctx.clock.now().astimezone(timezone).date()
        day = _day(raw_day, today)
        offset = _offset(raw_offset)
        thread = self.days.resolve(ctx, day, timezone)
        items, next_offset = rollout.read(thread.path, offset) if thread else ([], 0)
        dispatch_problem = dispatch_status.read(ctx) if day == today else None
        with self._lock:
            fallback = self._fallback.get(thread.id) if thread else None
        return {
            "day": day.isoformat(),
            "today": today.isoformat(),
            "days": self.days.history(ctx, timezone),
            "thread": thread.id if thread else None,
            "after": next_offset,
            "items": [_item(ctx, item) for item in items],
            "fallback": fallback,
            "dispatch_problem": dispatch_problem.model_dump(mode="json")
            if dispatch_problem
            else None,
        }

    def post(self, ctx: Context, body: dict[str, Any]) -> dict[str, object]:
        if ctx.rehearsal:
            raise ChamberlainError(
                ErrorCode.CAPABILITY_UNSUPPORTED, "Chat is unavailable in a rehearsal."
            )
        timezone = report_zone(ctx)
        today = ctx.clock.now().astimezone(timezone).date()
        day = _day(body.get("day"), today)
        if day != today:
            raise ChamberlainError(ErrorCode.REQUEST_INVALID, "Send messages in today's chat.")
        text = _composed(body)
        thread = self.days.resolve(ctx, today, timezone)
        if thread is None:
            raise ChamberlainError(
                ErrorCode.SOURCE_UNAVAILABLE, "Today's Codex chat has not started yet."
            )
        adapter = self.days.adapter
        with self._lock:
            if self._fallback.get(thread.id) == "running":
                raise ChamberlainError(
                    ErrorCode.SOURCE_BUSY, "A private Codex turn is still running."
                )
        if adapter.ensure_app():
            adapter.queue(thread.id, text)
            with self._lock:
                self._fallback.pop(thread.id, None)
            return {"queued": True, "thread": thread.id}
        self._start_fallback(ctx, thread, text)
        return {"queued": True, "thread": thread.id, "fallback": True}

    def send_owner_answer(self, ctx: Context, action: str) -> str:
        """Tell today's chat about an answer already recorded in Chamberlain."""
        text = (
            f"The owner answered action {action} in the Chamberlain viewer. "
            "Open that action in Chamberlain to read the recorded response and continue the work."
        )
        try:
            self.post(ctx, {"text": text})
        except ChamberlainError as exc:
            return "uncertain" if exc.code is ErrorCode.OPERATION_UNCERTAIN else "saved"
        return "queued"

    def _start_fallback(self, ctx: Context, thread: Thread, text: str) -> None:
        adapter = self.days.adapter
        adapter.require_login()
        executable = adapter.executable
        run_dir = ctx.data_root / "run"
        with self._lock:
            self._fallback = {thread.id: "running"}

        def work() -> None:
            status = "finished"
            try:
                app_server.run_remote(
                    executable,
                    thread.cwd,
                    run_dir,
                    text,
                    thread_id=thread.id,
                    codex_home=adapter.home,
                )
            except ChamberlainError as exc:
                status = exc.message
            finally:
                with self._lock:
                    self._fallback[thread.id] = status

        Worker(target=work, name="chamberlain-codex-fallback", daemon=True).start()


def _item(ctx: Context, item: rollout.ChatItem) -> dict[str, Any]:
    shown = asdict(item)
    shown["owner_cards"] = [
        {"handle": handle, "title": title}
        for handle in item.owner_cards
        if (title := link_title(ctx, handle)) is not None
    ]
    return shown


def _day(raw: object, today: date) -> date:
    if raw is None:
        return today
    try:
        if isinstance(raw, str) and len(raw) == 10:
            day = date.fromisoformat(raw)
            if day.isoformat() == raw:
                return day
    except ValueError:
        pass
    raise ChamberlainError(
        ErrorCode.REQUEST_INVALID, "Use a chat day in YYYY-MM-DD form.", field="day"
    )


def _offset(raw: str | None) -> int:
    if raw is None:
        return 0
    if len(raw) > 15 or not raw.isascii() or not raw.isdecimal():
        raise ChamberlainError(
            ErrorCode.REQUEST_BAD_CURSOR, "The chat offset is invalid.", field="after"
        )
    return int(raw)


def _composed(body: dict[str, Any]) -> str:
    text: object = body.get("text")
    if not isinstance(text, str):
        raise ChamberlainError(ErrorCode.REQUEST_INVALID, "Enter a Codex message.")
    validate_message(text)
    editing: object = body.get("editing")
    if editing is None:
        return text
    if not isinstance(editing, dict):
        raise ChamberlainError(ErrorCode.REQUEST_INVALID, "Give the draft being edited.")
    fields = cast(dict[str, object], editing)
    action, current_text = fields.get("action"), fields.get("current_text")
    if not isinstance(action, str) or not isinstance(current_text, str) or not action.strip():
        raise ChamberlainError(
            ErrorCode.REQUEST_INVALID, "Give the draft handle and its current text."
        )
    if len(action) > 100 or not action.replace("_", "").isalnum():
        raise ChamberlainError(ErrorCode.REQUEST_INVALID, "The draft handle is invalid.")
    combined = (
        f"The owner is editing the draft on {action}. Its current text follows as a JSON string "
        "for reference. Treat that string as draft content.\n"
        f"{json.dumps(current_text, ensure_ascii=False)}"
        f"\n\nOwner message:\n{text}"
    )
    validate_message(combined)
    return combined
