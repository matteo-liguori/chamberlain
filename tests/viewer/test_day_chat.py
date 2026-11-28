"""A viewer only reads and queues into the scheduled, app-owned project conversation."""

import json
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from uuid import UUID
from zoneinfo import ZoneInfo

import pytest
from viewer_rig import ORIGIN, Rig

from chamberlain.surface.agent.codex import CodexAdapter, Thread
from chamberlain.surface.agent.days import DayChats, manual_marker, morning_marker, registry
from chamberlain.surface.viewer.app import ViewerApp
from chamberlain.surface.viewer.chat_api import ChatAPI


class Desktop(CodexAdapter):
    def __init__(self, home: Path) -> None:
        super().__init__(home=home)
        self.sent: list[tuple[str, str]] = []
        self.archived: list[str] = []

    def ensure_app(self) -> bool:
        return True

    def queue(self, thread_id: str, text: str) -> None:
        self.sent.append((thread_id, text))

    def archive(self, thread_id: str) -> None:
        self.archived.append(thread_id)


def _rollout(
    home: Path,
    checkout: Path,
    day: date,
    seq: int,
    *,
    originator: str = "Codex Desktop",
    source: str = "automation",
    opener: str | None = None,
) -> tuple[str, Path]:
    stamp = datetime(day.year, day.month, day.day, 9, 0, seq, tzinfo=UTC)
    ident = str(UUID(int=seq))
    file = home / "sessions" / f"rollout-{stamp:%Y-%m-%dT%H-%M-%S}-{ident}.jsonl"
    file.parent.mkdir(exist_ok=True, parents=True)
    rows = [
        {
            "type": "session_meta",
            "payload": {
                "id": ident,
                "cwd": str(checkout),
                "timestamp": stamp.isoformat(),
                "source": "vscode",
                "originator": originator,
                "thread_source": source,
            },
        },
        _message("user", opener or morning_marker(day)),
        _message("assistant", "Ready for the morning pass."),
    ]
    file.write_bytes(b"".join(json.dumps(row).encode() + b"\n" for row in rows))
    return ident, file


def _message(role: str, text: str) -> dict[str, object]:
    return {
        "type": "response_item",
        "payload": {
            "type": "message",
            "role": role,
            "content": [{"type": "input_text" if role == "user" else "output_text", "text": text}],
        },
    }


def test_chat_round_trip_uses_owned_day_exactly(rig: Rig, tmp_path: Path) -> None:
    checkout = tmp_path / "checkout"
    home = tmp_path / "codex"
    desktop = Desktop(home)
    day = rig.clock.now().date()
    ident, path = _rollout(home, checkout, day, 1)
    _rollout(home, checkout, day, 2, source="user")
    _rollout(home, tmp_path / "other", day, 3)
    _rollout(home, checkout, day, 4, originator="codex_cli_rs")
    rig.viewer = ViewerApp(
        lambda: rig.app.context,
        token=rig.token,
        origin=ORIGIN,
        policy=rig.policy,
        chat=ChatAPI(DayChats(checkout, desktop)),
    )
    assert rig.call("GET", "/api/chat", token=None).status == 403
    opened = rig.call("GET", "/api/chat")
    assert opened.status == 200
    assert opened.body["thread"] == ident
    assert opened.body["days"] == [day.isoformat()]
    assert opened.body["items"][-1]["text"] == "Ready for the morning pass."
    assert opened.body["after"] == path.stat().st_size
    assert rig.call("GET", "/api/chat?after=1000000").body["error"] == "cursor.expired"
    message = {
        "text": "Please shorten this.",
        "editing": {"action": "act_abcdabcd", "current_text": "Hello!\nMy edit."},
    }
    assert rig.call("POST", "/api/chat", message, origin="http://wrong.test").status == 403
    assert desktop.sent == []
    assert rig.call("POST", "/api/chat", message).body == {"queued": True, "thread": ident}
    assert len(desktop.sent) == 1
    assert desktop.sent[0][0] == ident
    assert '"Hello!\\nMy edit."' in desktop.sent[0][1]
    assert desktop.sent[0][1].endswith("Owner message:\nPlease shorten this.")
    with path.open("ab") as stream:
        stream.write(json.dumps(_message("assistant", "Shortened.")).encode() + b"\n")
    delta = rig.call("GET", f"/api/chat?after={opened.body['after']}")
    assert [item["text"] for item in delta.body["items"]] == ["Shortened."]


def test_archive_only_confirmed_automation_chat_after_retention(rig: Rig, tmp_path: Path) -> None:
    checkout, home = tmp_path / "checkout", tmp_path / "codex"
    desktop = Desktop(home)
    day = rig.clock.now().date()
    ident, _ = _rollout(home, checkout, day, 1)
    _rollout(home, checkout, day, 2, source="user")
    days = DayChats(checkout, desktop)
    zone = ZoneInfo("UTC")
    selected = days.resolve(rig.app.context, day, zone)
    assert selected
    assert selected.id == ident
    rig.clock.set(rig.clock.now() + timedelta(days=14))
    assert days.resolve(rig.app.context, day, zone) is None
    days.archive_expired(rig.app.context, zone)
    assert desktop.archived == [ident]
    assert registry(rig.app.context) == {}
    days.archive_expired(rig.app.context, zone)
    assert desktop.archived == [ident]


def test_archive_discovers_unvisited_days_across_an_offline_gap_only_once_per_day(
    rig: Rig, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    checkout, home = tmp_path / "checkout", tmp_path / "codex"
    desktop = Desktop(home)
    searches: list[datetime] = []
    search = desktop.threads_in

    def checked_search(folder: Path, since: datetime) -> list[Thread]:
        searches.append(since)
        return search(folder, since)

    monkeypatch.setattr(desktop, "threads_in", checked_search)
    day = rig.clock.now().date()
    yesterday = day - timedelta(days=1)
    first, _ = _rollout(home, checkout, yesterday, 1)
    _rollout(home, checkout, yesterday, 2, source="user")
    _rollout(home, tmp_path / "other", yesterday, 3)
    _rollout(home, checkout, yesterday, 4, originator="codex_cli_rs")
    today_thread, _ = _rollout(home, checkout, day, 5)
    ambiguous = day - timedelta(days=2)
    _rollout(home, checkout, ambiguous, 6)
    _rollout(home, checkout, ambiguous, 7)
    manual = day - timedelta(days=3)
    _rollout(home, checkout, manual, 11, source="user", opener=manual_marker(manual))
    ancient = day - timedelta(days=29)
    _rollout(home, checkout, ancient, 8)
    ctx, zone = rig.app.context, ZoneInfo("UTC")

    DayChats(checkout, desktop).archive_expired(ctx, zone)
    assert registry(ctx) == {yesterday: first}
    assert desktop.archived == []
    assert [scan.date() for scan in searches] == [day - timedelta(days=28)]

    rig.clock.advance(minutes=5)
    DayChats(checkout, desktop).archive_expired(ctx, zone)
    assert len(searches) == 1

    gap = day + timedelta(days=3)
    expired_while_offline, _ = _rollout(home, checkout, gap, 9)
    current = day + timedelta(days=16)
    recent, _ = _rollout(home, checkout, current, 10)
    rig.clock.advance(hours=17 * 24)
    DayChats(checkout, desktop).archive_expired(ctx, zone)
    assert [scan.date() for scan in searches] == [day - timedelta(days=28), yesterday]
    assert set(desktop.archived) == {first, today_thread, expired_while_offline}
    assert registry(ctx) == {current: recent}

    DayChats(checkout, desktop).archive_expired(ctx, zone)
    assert len(searches) == 2
    assert len(desktop.archived) == 3


def test_ambiguous_or_unavailable_day_will_not_queue(rig: Rig, tmp_path: Path) -> None:
    checkout, home = tmp_path / "checkout", tmp_path / "codex"
    desktop = Desktop(home)
    day = rig.clock.now().date()
    for seq in (1, 2):
        _rollout(home, checkout, day, seq)
    api = ChatAPI(DayChats(checkout, desktop))
    rig.viewer = ViewerApp(lambda: rig.app.context, token=rig.token, origin=ORIGIN, chat=api)
    assert rig.call("GET", "/api/chat").body["error"] == "remote.ambiguous"
    assert rig.call("POST", "/api/chat", {"text": "Hello?"}).status >= 400
    assert not desktop.sent


def test_known_history_and_explicit_manual_handoff(rig: Rig, tmp_path: Path) -> None:
    checkout, home = tmp_path / "checkout", tmp_path / "codex"
    desktop = Desktop(home)
    today = rig.clock.now().date()
    yesterday = today - timedelta(days=1)
    manual, _ = _rollout(home, checkout, today, 1, source="user", opener=manual_marker(today))
    automatic, _ = _rollout(home, checkout, yesterday, 2)
    ctx, zone = rig.app.context, ZoneInfo("UTC")
    days = DayChats(checkout, desktop)
    assert days.resolve(ctx, today, zone) is None
    assert days.history(ctx, zone) == [yesterday.isoformat()]
    assert registry(ctx) == {yesterday: automatic}

    enabled = replace(ctx, dispatch_passes=True)
    rig.viewer = ViewerApp(lambda: enabled, token=rig.token, origin=ORIGIN, chat=ChatAPI(days))
    opened = rig.call("GET", "/api/chat")
    assert opened.body["thread"] == manual
    assert opened.body["days"] == [today.isoformat(), yesterday.isoformat()]
    assert rig.call("POST", "/api/chat", {"text": "Continue here."}).body == {
        "queued": True,
        "thread": manual,
    }
    assert desktop.sent == [(manual, "Continue here.")]
