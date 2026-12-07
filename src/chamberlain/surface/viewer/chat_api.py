"""The viewer's window onto the scheduled, app-owned Codex conversation."""

import difflib
import json
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass
from datetime import date, timedelta
from pathlib import Path
from threading import Lock
from typing import Any, cast
from zoneinfo import ZoneInfo

from chamberlain.app.context import Context
from chamberlain.attention.repo import scheduled_pass_in_progress
from chamberlain.runs import dispatch_repo, dispatch_status
from chamberlain.runs.plan import report_zone
from chamberlain.runs.schedule import chat_title
from chamberlain.schema.errors import ChamberlainError, ErrorCode
from chamberlain.store.schema import CLAUDE_DAYS_KEY
from chamberlain.surface.agent import app_server, claude_days, rollout, transcript
from chamberlain.surface.agent.codex import (
    MAX_QUEUE_UTF16_UNITS,
    Thread,
    message_units,
    validate_message,
)
from chamberlain.surface.agent.days import RETENTION, DayChats, registry
from chamberlain.surface.agent.dispatch import open_thread
from chamberlain.surface.agent.jsonl import ChatItem
from chamberlain.surface.viewer.background import Spawn, in_background
from chamberlain.surface.viewer.owner_api import (
    OWNER_OUTCOMES,
    draft_for,
    link_title,
    recorded_answer,
)
from chamberlain.surface.viewer.restart import Activity

PICKUP_WAIT = 10.0
"""Seconds after queueing before the page is told that Codex has not opened the chat."""
_WATCH_LIMIT = 600.0
QUOTE_LIMIT = 4000
"""Characters of a draft quoted to Codex for "Ask for changes"; the full draft stays on its card."""
ANSWER_QUOTE_LIMIT = 1500
"""Characters of an owner's answer put in the chat message; the whole is on the action."""

_SETTLED = frozenset({"seen", "saved", "failed"})
_SETTLED_SHOWN = 600.0
"""A finished delivery is shown this long, so an old failure is not shown for the whole day."""


_IN_BACKGROUND = in_background("chamberlain-codex-delivery")


@dataclass
class _Delivery:
    state: str  # sending, queued, waiting, seen, saved, failed
    message: str = ""
    code: str = ""
    at: float = 0.0


class ChatAPI:
    """Chat reads and sends. Everything that talks to Codex Desktop runs in a background worker
    (starting the app, signing in, queueing and the fallback take up to a minute), so the
    viewer's single serving thread never waits on it. Workers touch no database connection:
    the chat, its thread and the data root are resolved first, on the serving thread."""

    def __init__(
        self,
        days: DayChats,
        *,
        spawn: Spawn = _IN_BACKGROUND,
        sleep: Callable[[float], None] = time.sleep,
        elapsed: Callable[[], float] = time.monotonic,
        activity: Activity | None = None,
    ) -> None:
        self.days = days
        self._activity = activity or Activity()
        self._spawn = spawn
        self._sleep = sleep
        self._elapsed = elapsed
        self._lock = Lock()
        self._fallback: dict[str, str] = {}
        self._delivery: dict[str, _Delivery] = {}

    def _start(self, work: Callable[[], None]) -> None:
        self._spawn(self._activity.wrap(work))

    def read(self, ctx: Context, raw_day: str | None, raw_offset: str | None) -> dict[str, Any]:
        timezone = report_zone(ctx)
        today = ctx.clock.now().astimezone(timezone).date()
        day = _day(raw_day, today)
        offset = _offset(raw_offset)
        claude = ctx.agent == "claude"
        thread = _claude_thread(ctx, day) if claude else self.days.resolve(ctx, day, timezone)
        reader = transcript.read_page if claude else rollout.read_page
        items, next_offset, more = (
            reader(thread.path, offset) if thread and thread.path.is_file() else ([], 0, False)
        )
        dispatch_problem = dispatch_status.read(ctx) if day == today else None
        with self._lock:
            fallback = self._fallback.get(thread.id) if thread else None
            delivery = self._delivery.get(thread.id if thread else _new_key(day))
        if (
            delivery is not None
            and delivery.state in _SETTLED
            and self._elapsed() - delivery.at > _SETTLED_SHOWN
        ):
            delivery = None
        return {
            "day": day.isoformat(),
            "today": today.isoformat(),
            "agent": ctx.agent,
            "days": _claude_days(ctx, today) if claude else self.days.history(ctx, timezone),
            "thread": thread.id if thread else None,
            "after": next_offset,
            "more": more,
            "items": [_item(ctx, item) for item in items],
            "fallback": fallback,
            "delivery": None if delivery is None else asdict(delivery),
            "notice": None if claude else self.days.notice(day),
            "dispatch_problem": dispatch_problem.model_dump(mode="json")
            if dispatch_problem
            else None,
        }

    def post(
        self, ctx: Context, body: dict[str, Any], *, allow_fallback: bool = True
    ) -> dict[str, object]:
        """Accept a message and return at once; its status flows through `read`'s `delivery`."""
        if ctx.rehearsal:
            raise ChamberlainError(
                ErrorCode.CAPABILITY_UNSUPPORTED, "Chat is unavailable in a rehearsal."
            )
        timezone = report_zone(ctx)
        today = ctx.clock.now().astimezone(timezone).date()
        day = _day(body.get("day"), today)
        if day != today:
            raise ChamberlainError(ErrorCode.REQUEST_INVALID, "Send messages in today's chat.")
        text = _composed(ctx, body)
        if ctx.agent == "claude":
            return self._post_claude(ctx, today, text)
        thread = self.days.resolve(ctx, today, timezone)
        if thread is None and not ctx.dispatch_passes:
            raise ChamberlainError(
                ErrorCode.SOURCE_UNAVAILABLE, "Today's Codex chat has not started yet."
            )
        # With no chat yet (dispatch mode only) the worker creates it. The day and zone are
        # fixed here, so the worker touches no database.
        key = thread.id if thread else _new_key(today)
        run_dir = ctx.data_root / "run"
        with self._lock:
            if thread is not None and self._fallback.get(thread.id) == "running":
                raise ChamberlainError(
                    ErrorCode.SOURCE_BUSY, "A private Codex turn is still running."
                )
            current = self._delivery.get(key)
            if current is not None and current.state == "sending":
                raise ChamberlainError(
                    ErrorCode.SOURCE_BUSY, "The previous message is still being sent."
                )
            self._delivery[key] = _Delivery("sending", at=self._elapsed())
            if thread is not None:
                self._fallback.pop(thread.id, None)
        self._start(
            lambda: self._deliver(thread, key, today, timezone, text, run_dir, allow_fallback)
        )
        return {"queued": False, "pending": True, "thread": thread.id if thread else None}

    def _post_claude(self, ctx: Context, today: date, text: str) -> dict[str, object]:
        """A message to Claude is a turn in the day's session, run in a background worker. It
        waits for a pass that is running: two turns must not share one session."""
        thread = _claude_thread(ctx, today)
        if thread is None:
            raise ChamberlainError(
                ErrorCode.SOURCE_UNAVAILABLE,
                "Today's Claude chat has not started yet. The morning pass starts it.",
            )
        if dispatch_repo.pending(ctx.db) is not None or scheduled_pass_in_progress(ctx.db):
            raise ChamberlainError(
                ErrorCode.SOURCE_BUSY, "A pass is running. Send the message when it has finished."
            )
        runner, root, key = self.days.claude, ctx.data_root, thread.id
        first, name = not runner.has_session(key), chat_title(today.isoformat())
        with self._lock:
            current = self._delivery.get(key)
            if current is not None and current.state in ("sending", "queued"):
                raise ChamberlainError(ErrorCode.SOURCE_BUSY, "Claude is still working.")
            self._delivery[key] = _Delivery("sending", at=self._elapsed())

        def work() -> None:
            self._set(key, "queued", "Claude is working on it.")
            try:
                runner.require_login()
                runner.run_turn(root, key, text, first=first, name=name if first else None)
            except ChamberlainError as exc:
                self._set(key, "failed", exc.message, exc.code.value)
            else:
                self._set(key, "seen", "Claude has answered.")

        self._start(work)
        return {"queued": False, "pending": True, "thread": key}

    def send_owner_answer(self, ctx: Context, action: str) -> str:
        """Tell today's chat about an answer already recorded in Chamberlain.

        The answer is saved first and is the whole of the owner's act. This only queues a
        pointer to it and never starts a private agent session (`allow_fallback=False`): with
        Desktop closed, the chat reads the answer at its next pass.
        """
        text = _answer_message(ctx, action)
        try:
            self.post(ctx, {"text": text}, allow_fallback=False)
        except ChamberlainError as exc:
            return "uncertain" if exc.code is ErrorCode.OPERATION_UNCERTAIN else "saved"
        return "pending"

    # --- the background worker ---------------------------------------------------------

    def _set(self, key: str, state: str, message: str = "", code: str = "") -> None:
        with self._lock:
            self._delivery[key] = _Delivery(state, message, code, self._elapsed())

    def _deliver(
        self,
        thread: Thread | None,
        key: str,
        day: date,
        zone: ZoneInfo,
        text: str,
        run_dir: Path,
        allow_fallback: bool,
    ) -> None:
        adapter = self.days.adapter
        created = thread is None
        try:
            if thread is None:
                # A new chat is only useful with Desktop to run it; creating one first and
                # finding no Desktop would leave an idle chat behind.
                if not adapter.ensure_app():
                    self._set(
                        key, "saved", "Codex Desktop is not running. Send it again once it is."
                    )
                    return
                thread = self.days.ensure(day, zone)
                with self._lock:
                    self._delivery.pop(key, None)
                key = thread.id
                self._set(key, "sending", "Started today's Codex chat.")
            baseline = _size(thread.path)
            if adapter.ensure_app():
                adapter.queue(thread.id, text)
                self._set(key, "queued", "Queued in Codex.")
                if created:
                    open_thread(self.days, thread.id)  # a cold chat stays idle until opened
                self._watch(thread, baseline)
            elif allow_fallback:
                self._run_fallback(thread, text, run_dir)
            else:
                self._set(
                    key,
                    "saved",
                    "Codex Desktop is not running. The chat will see your answer at its next pass.",
                )
        except ChamberlainError as exc:
            self._set(key, "failed", exc.message, exc.code.value)
        except Exception:
            self._set(key, "failed", "The message could not be sent to Codex.")
            raise

    def _watch(self, thread: Thread, baseline: int) -> None:
        """Poll the rollout for the new user item. None after `PICKUP_WAIT`: say so."""
        started = self._elapsed()
        waiting = False
        while True:
            if _user_item_after(thread.path, baseline):
                self._set(thread.id, "seen", "Codex has the message.")
                return
            waited = self._elapsed() - started
            if waited >= PICKUP_WAIT and not waiting:
                waiting = True
                self._set(thread.id, "waiting", "Waiting for Codex to open this chat.")
            if waited >= _WATCH_LIMIT:
                return
            self._sleep(1.0)

    def _run_fallback(self, thread: Thread, text: str, run_dir: Path) -> None:
        adapter = self.days.adapter
        adapter.require_login()
        executable = adapter.executable
        with self._lock:
            self._fallback = {thread.id: "running"}
        self._set(thread.id, "queued", "Codex Desktop is not running. A private turn is running.")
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
        self._set(thread.id, "seen" if status == "finished" else "failed", status)


def _claude_thread(ctx: Context, day: date) -> Thread | None:
    session = registry(ctx, CLAUDE_DAYS_KEY).get(day)
    return None if session is None else claude_days.as_thread(ctx, session, ctx.clock.now())


def _claude_days(ctx: Context, today: date) -> list[str]:
    first = today - RETENTION + timedelta(days=1)
    mapping = registry(ctx, CLAUDE_DAYS_KEY)
    return [day.isoformat() for day in sorted(mapping, reverse=True) if first <= day <= today]


def _new_key(day: date) -> str:
    """Delivery state for a day whose chat is still being created and has no thread ID yet."""
    return f"new:{day.isoformat()}"


def _size(path: Path) -> int:
    try:
        return path.stat().st_size
    except OSError:
        return 0


def _user_item_after(path: Path, offset: int) -> bool:
    try:
        items, _, _ = rollout.read_page(path, offset)
    except ChamberlainError:
        return False
    return any(item.kind == "user" for item in items)


def _item(ctx: Context, item: ChatItem) -> dict[str, Any]:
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


def _composed(ctx: Context, body: dict[str, Any]) -> str:
    text: object = body.get("text")
    if not isinstance(text, str):
        raise ChamberlainError(ErrorCode.REQUEST_INVALID, "Enter a message.")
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
    held = draft_for(ctx, action)
    # A long draft is quoted in part; Codex is told where the whole of it is.
    limit = QUOTE_LIMIT
    while True:
        combined = _with_quote(action, current_text, limit, text, held)
        over = message_units(combined) - MAX_QUEUE_UTF16_UNITS
        if over <= 0:
            return combined
        if limit <= 0:
            raise ChamberlainError(
                ErrorCode.REQUEST_TOO_LARGE,
                f"Your message is {over} characters too long to send with the draft attached. "
                "Shorten it, or send it without asking for changes to the draft.",
            )
        limit = max(0, limit - max(over, 200))


def _answer_message(ctx: Context, action: str) -> str:
    """The owner's answer stated outright, from the stored record, else the pointer."""
    try:
        recorded = recorded_answer(ctx, action)
    except Exception:
        recorded = None
    if recorded is None:
        return (
            f"The owner answered action {action} in the Chamberlain viewer. "
            "Open that action in Chamberlain to read the recorded response and continue the work. "
            "Use Google Chrome for any browsing."
        )
    title, card, outcome = (" ".join(part.split()) for part in recorded)
    if outcome == OWNER_OUTCOMES["done"]:
        said = "Done."
    elif outcome == OWNER_OUTCOMES["decline"]:
        said = "Not doing it."
    else:
        outcome = recorded[2].strip()
        if len(outcome) > ANSWER_QUOTE_LIMIT:
            outcome = outcome[:ANSWER_QUOTE_LIMIT].rstrip() + "…"
        said = f'Answered. "{outcome}"'
    return (
        f'Owner\'s answer to "{title}" (card "{card}", {action}): {said} '
        "Continue the work in Chamberlain; use Google Chrome for any browsing."
    )


def _with_quote(
    action: str, current_text: str, limit: int, text: str, held: tuple[str, str] | None = None
) -> str:
    quoted = current_text
    if len(current_text) > limit:
        quoted = current_text[:limit] + f"\n(the full draft is on card {action})"
    amend = ""
    if held is not None:
        op, original = held
        diff = "\n".join(
            difflib.unified_diff(original.splitlines(), current_text.splitlines(), lineterm="", n=1)
        )
        amend = (
            f"\nChanges from the original held draft ({op}), as a JSON string of draft content:\n"
            f"{json.dumps(diff[:limit], ensure_ascii=False)}\n"
            f"To amend that same draft, propose the new mail.send with replaces: {op}."
        )
    return (
        f"The owner is editing the draft on {action}. Its current text follows as a JSON string "
        "for reference. Treat that string as draft content.\n"
        f"{json.dumps(quoted, ensure_ascii=False)}{amend}"
        f"\n\nOwner message:\n{text}"
    )
