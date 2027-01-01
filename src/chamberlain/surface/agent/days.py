"""Find the scheduled Codex conversation for a profile day, and retain its local mapping."""

import json
import threading
from collections.abc import Callable, Mapping, Sequence
from datetime import date, datetime, time, timedelta
from pathlib import Path
from time import monotonic
from typing import cast
from uuid import UUID
from zoneinfo import ZoneInfo

from chamberlain.app.context import Context
from chamberlain.domain.timefmt import local_date
from chamberlain.schema.errors import ChamberlainError, ErrorCode
from chamberlain.store.db import transaction
from chamberlain.store.schema import (
    CHAT_DAYS_KEY,
    CHAT_RETENTION_SCAN_KEY,
    get_state,
    set_state,
)
from chamberlain.surface.agent import rollout
from chamberlain.surface.agent.claude import ClaudeRunner
from chamberlain.surface.agent.codex import CodexAdapter, Thread

RETENTION = timedelta(days=14)
_RETENTION_DISCOVERY_WINDOW = 2 * RETENTION
_SCAN_INTERVAL = 12.0
"""Seconds an answer of `resolve` (and a sessions-folder scan) is reused."""
_HISTORY_INTERVAL = 3600.0
# The existing desktop automation has this exact opening line. Once a generated
# morning opener is in use, its per-date marker identifies that opener directly.
_LEGACY_OPENER = (
    "This is the only recurring mail automation. Codex starts a fresh chat for each daily run. "
    "At startup, determine today's date in Europe/London and rename this chat with "
    'set_thread_title to "Mail check DD/MM/YYYY" using that date. '
    "Keep that title for all three passes."
)


def morning_marker(day: date) -> str:
    return f"Chamberlain scheduled morning pass {day.isoformat()}"


def manual_marker(day: date) -> str:
    return f"Chamberlain day chat {day.isoformat()}"


def _activity(thread: Thread) -> tuple[float, datetime, str]:
    try:
        modified = thread.path.stat().st_mtime
    except OSError:
        modified = 0.0
    return modified, thread.started_at, thread.id


def registry(ctx: Context, key: str = CHAT_DAYS_KEY) -> dict[date, str]:
    raw = get_state(ctx.db, key)
    if raw is None:
        return {}
    try:
        data: object = json.loads(raw)
        if not isinstance(data, dict):
            raise ValueError
        entries = cast(dict[object, object], data)
        return {
            date.fromisoformat(key): str(UUID(thread))
            for key, thread in entries.items()
            if isinstance(key, str) and isinstance(thread, str)
        }
    except ValueError:
        raise ChamberlainError(
            ErrorCode.CONFIG_INVALID, "The day chat registry is invalid."
        ) from None


def _first_kept(today: date) -> date:
    return today - RETENTION + timedelta(days=1)


def kept_days(ctx: Context, today: date, key: str = CHAT_DAYS_KEY) -> list[str]:
    """The days whose chats are still kept, newest first."""
    first = _first_kept(today)
    return [d.isoformat() for d in sorted(registry(ctx, key), reverse=True) if first <= d <= today]


def write_registry(ctx: Context, value: dict[date, str], key: str = CHAT_DAYS_KEY) -> None:
    set_state(
        ctx.db,
        ctx.clock,
        key,
        json.dumps({day.isoformat(): thread for day, thread in sorted(value.items())}),
    )


class DayChats:
    def __init__(
        self,
        checkout: Path | None,
        adapter: CodexAdapter,
        *,
        elapsed: Callable[[], float] = monotonic,
        opener: Callable[[str], object] | None = None,
        claude: ClaudeRunner | None = None,
    ) -> None:
        self.checkout = checkout.resolve() if checkout else None
        self.adapter = adapter
        self.claude = claude or ClaudeRunner()
        """The other agent's runner, used when the profile's `tick.agent` is `claude`."""
        self._elapsed = elapsed
        self._history_at = float("-inf")
        self._threads: dict[str, Thread] = {}
        self._resolved: dict[tuple[date, bool, str], tuple[float, Thread | None]] = {}
        self._notices: dict[date, str] = {}
        self._creating = threading.Lock()
        self.opener = opener
        """Opens a `codex://` link in the desktop app. None where nothing should be launched."""

    def notice(self, day: date) -> str | None:
        """A one-line note when more than one chat matched the day and one was chosen."""
        return self._notices.get(day)

    def _owned(self, thread: Thread, zone: ZoneInfo, *, allow_manual: bool = False) -> bool:
        if thread.cwd.resolve() != self.checkout:
            return False
        opened = local_date(thread.started_at, zone)
        if allow_manual and thread.harness_created:
            return thread.has_opening_line(manual_marker(opened))
        if not thread.app_owned:
            return False
        if thread.thread_source == "automation":
            markers = (morning_marker(opened), _LEGACY_OPENER)
            return rollout.has_automation_opening_line(
                thread.path, thread.id, self.adapter.home, markers
            ) or any(thread.has_opening_line(marker) for marker in markers)
        return allow_manual and thread.has_opening_line(manual_marker(opened))

    def _thread(self, ident: str) -> Thread | None:
        thread = self._threads.get(ident)
        if thread is not None and thread.path.is_file():
            return thread
        return self.adapter.thread(ident)

    def resolve(self, ctx: Context, day: date, zone: ZoneInfo) -> Thread | None:
        """The day's chat. The answer, including "none", is kept for `_SCAN_INTERVAL` seconds so
        that a page polling every second does not re-read the sessions folder each time."""
        today = local_date(ctx.clock.now(), zone)
        checkout = self.checkout
        if checkout is None or not today - RETENTION < day <= today:
            return None
        key = (day, ctx.dispatch_passes, zone.key)
        now = self._elapsed()
        cached = self._resolved.get(key)
        if cached is not None and now < cached[0] + _SCAN_INTERVAL:
            return cached[1]
        thread = self._resolve(ctx, checkout, day, zone, today)
        self._resolved = {
            seen: kept for seen, kept in self._resolved.items() if now < kept[0] + _SCAN_INTERVAL
        }
        self._resolved[key] = (now, thread)
        return thread

    def _resolve(
        self, ctx: Context, checkout: Path, day: date, zone: ZoneInfo, today: date
    ) -> Thread | None:
        allow_manual = ctx.dispatch_passes
        ident = registry(ctx).get(day)
        if ident is not None:
            thread = self._thread(ident)
            if thread is not None and self._owned(thread, zone, allow_manual=True):
                self._threads[ident] = thread
                return thread
        matches = self._matches(checkout, day, zone, allow_manual)
        if len(matches) > 1:
            # Two chats on one day (for example one reopened by hand): keep the one with the
            # latest activity, remember it below, and say so rather than failing every page.
            matches.sort(key=_activity, reverse=True)
            self._notices[day] = (
                f"{len(matches)} Codex chats match {day.isoformat()}. "
                "Chamberlain is using the one with the latest activity."
            )
        if matches:
            thread = matches[0]
        elif allow_manual and day == today:
            thread = self._quiet_previous_day(ctx, day, zone)
        else:
            thread = None
        if thread is None:
            return None
        with transaction(ctx.db):
            mapping = registry(ctx)
            mapping[day] = thread.id
            write_registry(ctx, mapping)
        self._threads[thread.id] = thread
        return thread

    def _matches(
        self, checkout: Path, day: date, zone: ZoneInfo, allow_manual: bool
    ) -> list[Thread]:
        return [
            thread
            for thread in self.adapter.threads_in(checkout, datetime.combine(day, time(), zone))
            if local_date(thread.started_at, zone) == day
            and self._owned(thread, zone, allow_manual=allow_manual)
        ]

    def ensure(self, day: date, zone: ZoneInfo) -> Thread:
        """Today's chat, created through the adapter when none exists (dispatch mode only).

        Touches no database, so a background worker may call it. It remembers nothing durable:
        the next `resolve` on a thread with the database finds the chat by its marker and
        records it, exactly as it does for a chat the owner started by hand."""
        checkout = self.checkout
        if checkout is None:
            raise ChamberlainError(
                ErrorCode.SOURCE_NOT_CONFIGURED, "The Chamberlain checkout is not known."
            )
        with self._creating:
            found = self._matches(checkout, day, zone, True)
            if found:
                found.sort(key=_activity, reverse=True)
                return found[0]
            ident = self.adapter.create_chat(
                checkout, f"{manual_marker(day)}\nReply only: ready. Do not call any tool."
            )
            thread = self.adapter.thread(ident)
            if (
                thread is None
                or local_date(thread.started_at, zone) != day
                or not self._owned(thread, zone, allow_manual=True)
            ):
                raise ChamberlainError(
                    ErrorCode.SOURCE_UNAVAILABLE,
                    "Codex started a chat that Chamberlain does not recognise as today's. "
                    "Nothing was sent. Open the new chat link in Codex instead.",
                )
            self._threads[thread.id] = thread
            self._resolved.clear()
            return thread

    def _quiet_previous_day(self, ctx: Context, day: date, zone: ZoneInfo) -> Thread | None:
        yesterday = day - timedelta(days=1)
        previous = self.resolve(ctx, yesterday, zone)
        if previous is None or local_date(previous.started_at, zone) != yesterday:
            return None
        return previous if rollout.can_continue_quiet_day(previous.path) else None

    def history(self, ctx: Context, zone: ZoneInfo) -> list[str]:
        if self.checkout is None:
            return []
        today = local_date(ctx.clock.now(), zone)
        first_day = _first_kept(today)
        now = self._elapsed()
        if now >= self._history_at + _HISTORY_INTERVAL:
            self._history_at = now
            matches = self._past_days(ctx, self.checkout, first_day, today, zone)
            if matches:
                with transaction(ctx.db):
                    self._remember_sole_matches(ctx, matches)
        return kept_days(ctx, today)

    def _past_days(
        self, ctx: Context, checkout: Path, since: date, today: date, zone: ZoneInfo
    ) -> dict[date, list[Thread]]:
        """The owner's chats from days before today, by local day, each once."""
        found: dict[date, dict[str, Thread]] = {}
        for thread in self.adapter.threads_in(checkout, datetime.combine(since, time(), zone)):
            day = local_date(thread.started_at, zone)
            if day < today and self._owned(thread, zone, allow_manual=ctx.dispatch_passes):
                found.setdefault(day, {})[thread.id] = thread
        return {day: list(threads.values()) for day, threads in found.items()}

    def _remember_sole_matches(self, ctx: Context, by_day: Mapping[date, Sequence[Thread]]) -> None:
        """Register a day's chat when it is the only match and the day is not yet mapped. Runs
        inside the caller's transaction."""
        mapping = registry(ctx)
        for day, threads in by_day.items():
            if len(threads) == 1 and day not in mapping:
                mapping[day] = threads[0].id
                self._threads[threads[0].id] = threads[0]
        write_registry(ctx, mapping)

    def _discover_retained_days(
        self, ctx: Context, checkout: Path, today: date, zone: ZoneInfo
    ) -> bool:
        """Record exact-owned chats from complete days, once per profile day."""
        marker = f"{zone.key}:{today.isoformat()}"
        previous = get_state(ctx.db, CHAT_RETENTION_SCAN_KEY)
        if previous == marker:
            return False
        floor = today - _RETENTION_DISCOVERY_WINDOW
        since = floor
        if previous is not None:
            previous_zone, _, previous_day = previous.rpartition(":")
            if previous_zone == zone.key:
                try:
                    last_day = date.fromisoformat(previous_day)
                except ValueError:
                    last_day = today
                if last_day < today:
                    # Overlap a day in case a prior rollout had not written its opener yet.
                    since = max(floor, last_day - timedelta(days=1))

        by_day = self._past_days(ctx, checkout, since, today, zone)
        with transaction(ctx.db):
            if get_state(ctx.db, CHAT_RETENTION_SCAN_KEY) != previous:
                return False
            self._remember_sole_matches(ctx, by_day)
            set_state(ctx.db, ctx.clock, CHAT_RETENTION_SCAN_KEY, marker)
        return True

    def archive_expired(self, ctx: Context, zone: ZoneInfo) -> None:
        if self.checkout is None:
            return
        today = local_date(ctx.clock.now(), zone)
        if not self._discover_retained_days(ctx, self.checkout, today, zone):
            return
        cutoff = today - RETENTION
        mapping = registry(ctx)
        use = {ident for day, ident in mapping.items() if day > cutoff}
        for ident in dict.fromkeys(ident for day, ident in mapping.items() if day <= cutoff):
            if ident not in use:
                thread = self._thread(ident)
                if thread is not None and self._owned(thread, zone, allow_manual=True):
                    self.adapter.archive(ident)
            with transaction(ctx.db):
                current = registry(ctx)
                write_registry(
                    ctx,
                    {
                        day: saved
                        for day, saved in current.items()
                        if saved != ident or day > cutoff
                    },
                )
            self._threads.pop(ident, None)
            self._resolved.clear()
