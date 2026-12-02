"""A viewer only reads and queues into the scheduled, app-owned project conversation."""

import json
import os
from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from uuid import UUID
from zoneinfo import ZoneInfo

import pytest
from viewer_rig import ORIGIN, Rig

from chamberlain.memory.cards import CardService
from chamberlain.ports.clock import Clock
from chamberlain.surface.agent import app_server
from chamberlain.surface.agent.codex import CodexAdapter, Thread
from chamberlain.surface.agent.days import DayChats, manual_marker, morning_marker, registry
from chamberlain.surface.viewer import chat_api, owner_api, views
from chamberlain.surface.viewer.app import ViewerApp
from chamberlain.surface.viewer.chat_api import ChatAPI
from chamberlain.surface.viewer.restart import Activity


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


class Ticks:
    """Time that only moves when the code sleeps, so a waiting loop ends at once."""

    def __init__(self) -> None:
        self.now = 0.0

    def sleep(self, seconds: float) -> None:
        self.now += seconds

    def __call__(self) -> float:
        return self.now


def _chat(
    days: DayChats,
    *,
    spawn: Callable[[Callable[[], None]], None] | None = None,
    activity: Activity | None = None,
) -> ChatAPI:
    ticks = Ticks()
    return ChatAPI(
        days,
        spawn=spawn or (lambda work: work()),
        sleep=ticks.sleep,
        elapsed=ticks,
        activity=activity,
    )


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
        chat=_chat(DayChats(checkout, desktop)),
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
    assert rig.call("POST", "/api/chat", message).body == {
        "queued": False,
        "pending": True,
        "thread": ident,
    }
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


def test_two_chats_on_one_day_use_the_busiest_and_say_so(rig: Rig, tmp_path: Path) -> None:
    checkout, home = tmp_path / "checkout", tmp_path / "codex"
    desktop = Desktop(home)
    day = rig.clock.now().date()
    _, older = _rollout(home, checkout, day, 1)
    newer_id, newer = _rollout(home, checkout, day, 2)
    os.utime(older, (1_000, 1_000))
    os.utime(newer, (2_000, 2_000))
    api = _chat(DayChats(checkout, desktop))
    rig.viewer = ViewerApp(lambda: rig.app.context, token=rig.token, origin=ORIGIN, chat=api)
    opened = rig.call("GET", "/api/chat")
    assert opened.status == 200
    assert opened.body["thread"] == newer_id
    assert "2 Codex chats" in opened.body["notice"]
    assert rig.call("POST", "/api/chat", {"text": "Hello?"}).status == 200
    assert desktop.sent == [(newer_id, "Hello?")]
    # The Schedule page draws with the same notice instead of failing.
    enabled = replace(rig.app.context, dispatch_passes=True)
    shown = views.runs(enabled, api.days)
    assert "2 Codex chats" in shown["dispatch"]["notice"]
    # Later activity in the other chat does not move the day's chat: the registry wins.
    os.utime(older, (3_000, 3_000))
    api.days._resolved.clear()  # pyright: ignore[reportPrivateUsage]
    assert rig.call("GET", "/api/chat").body["thread"] == newer_id


def test_a_poll_does_not_rescan_the_sessions_folder_for_twelve_seconds(
    rig: Rig, tmp_path: Path
) -> None:
    checkout, home = tmp_path / "checkout", tmp_path / "codex"
    day = rig.clock.now().date()
    ctx, zone = rig.app.context, ZoneInfo("UTC")
    ticks = Ticks()

    class Counting(Desktop):
        scans = 0

        def threads_in(self, folder: Path, since: datetime) -> list[Thread]:
            self.scans += 1
            return super().threads_in(folder, since)

    desktop = Counting(home)
    days = DayChats(checkout, desktop, elapsed=ticks)
    assert days.resolve(ctx, day, zone) is None  # a negative answer is kept too
    ticks.now = 11
    assert days.resolve(ctx, day, zone) is None
    assert desktop.scans == 1
    _rollout(home, checkout, day, 1)
    ticks.now = 13
    assert days.resolve(ctx, day, zone) is not None
    assert desktop.scans == 2


def test_a_message_is_accepted_at_once_and_delivered_in_the_background(
    rig: Rig, tmp_path: Path
) -> None:
    checkout, home = tmp_path / "checkout", tmp_path / "codex"
    desktop = Desktop(home)
    ident, _ = _rollout(home, checkout, rig.clock.now().date(), 1)
    held: list[Callable[[], None]] = []
    rig.viewer = ViewerApp(
        lambda: rig.app.context,
        token=rig.token,
        origin=ORIGIN,
        chat=_chat(DayChats(checkout, desktop), spawn=held.append),
    )
    posted = rig.call("POST", "/api/chat", {"text": "Hello"})
    assert posted.body == {"queued": False, "pending": True, "thread": ident}
    assert desktop.sent == []
    assert rig.call("GET", "/api/chat").body["delivery"]["state"] == "sending"
    assert rig.call("POST", "/api/chat", {"text": "Again"}).body["error"] == "source.busy"
    held[0]()
    assert desktop.sent == [(ident, "Hello")]


def test_a_queued_message_codex_never_opens_shows_the_waiting_notice(
    rig: Rig, tmp_path: Path
) -> None:
    checkout, home = tmp_path / "checkout", tmp_path / "codex"
    day = rig.clock.now().date()
    _, path = _rollout(home, checkout, day, 1)

    class Opens(Desktop):
        def queue(self, thread_id: str, text: str) -> None:
            super().queue(thread_id, text)
            if text == "Seen":
                with path.open("ab") as stream:
                    stream.write(json.dumps(_message("user", text)).encode() + b"\n")

    api = _chat(DayChats(checkout, Opens(home)))
    rig.viewer = ViewerApp(lambda: rig.app.context, token=rig.token, origin=ORIGIN, chat=api)
    assert rig.call("POST", "/api/chat", {"text": "Seen"}).status == 200
    assert rig.call("GET", "/api/chat").body["delivery"]["state"] == "seen"
    assert rig.call("POST", "/api/chat", {"text": "Ignored"}).status == 200
    delivery = rig.call("GET", "/api/chat").body["delivery"]
    assert delivery["state"] == "waiting"
    assert delivery["message"] == "Waiting for Codex to open this chat."
    script = (STATIC / "chat.js").read_text(encoding="utf-8")
    assert "Waiting for Codex to open this chat." in script
    assert '"codex://threads/" + thread' in script


def test_an_owner_answer_never_starts_a_private_session_but_a_chat_message_may(
    rig: Rig, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    checkout, home = tmp_path / "checkout", tmp_path / "codex"
    ident, _ = _rollout(home, checkout, rig.clock.now().date(), 1)
    started: list[str] = []

    class Closed(Desktop):
        def ensure_app(self) -> bool:
            return False

        def require_login(self) -> None:
            return None

        @property
        def executable(self) -> Path:
            return tmp_path / "codex.exe"

    monkeypatch.setattr(
        app_server, "run_remote", lambda *args, **kwargs: started.append(kwargs["thread_id"])
    )
    api = _chat(DayChats(checkout, Closed(home)))
    ctx = rig.app.context
    assert api.send_owner_answer(ctx, "act_abcdabcd") == "pending"
    assert started == []
    delivery = api.read(ctx, None, None)["delivery"]
    assert delivery["state"] == "saved"
    assert "next pass" in delivery["message"]
    api.post(ctx, {"text": "A message from the owner."})
    assert started == [ident]


def test_an_owner_answer_reaches_the_chat_with_the_question_and_the_answer(
    rig: Rig, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The viewer caps an answer at 240 characters, so the chat's own cut is lowered to show it.
    monkeypatch.setattr(chat_api, "ANSWER_QUOTE_LIMIT", 60)
    checkout, home = tmp_path / "checkout", tmp_path / "codex"
    desktop = Desktop(home)
    _rollout(home, checkout, rig.clock.now().date(), 1)
    api = _chat(DayChats(checkout, desktop))
    ctx = rig.app.context
    service = CardService(ctx.db, rig.clock)
    card = service.create(title="Trip to  Lisbon")
    added = service.add_action(
        card.handle, None, title="Which   date works?", due_at=None, snooze_until=None,
        for_owner=True,
    )  # fmt: skip
    action = added.actions[0].handle
    long_answer = "Monday " + "x" * 200
    path = f"/api/owner/{action}/answer"
    done = owner_api.post(ctx, path, {"answer": long_answer, "version": added.version}, None)
    assert done is not None
    api.send_owner_answer(ctx, action)
    api.post(ctx, {"text": "flush"})  # the queue is only inspected, never started
    sent = next(text for _, text in desktop.sent if text != "flush")
    assert sent.startswith(
        f'Owner\'s answer to "Which date works?" (card "Trip to Lisbon", {action}): '
    )
    assert 'Answered. "Monday x' in sent
    assert long_answer not in sent
    assert '…" Continue the work in Chamberlain' in sent
    assert len(sent) < 300


def test_asking_for_changes_to_a_long_draft_quotes_part_and_points_to_the_card(
    rig: Rig, tmp_path: Path
) -> None:
    checkout, home = tmp_path / "checkout", tmp_path / "codex"
    desktop = Desktop(home)
    _rollout(home, checkout, rig.clock.now().date(), 1)
    api = _chat(DayChats(checkout, desktop))
    body = {
        "text": "Make it shorter.",
        "editing": {"action": "grant_abcdabcd", "current_text": "word " * 5000},
    }
    assert api.post(rig.app.context, body)["pending"] is True
    sent = desktop.sent[0][1]
    assert "(the full draft is on card grant_abcdabcd)" in sent
    assert len(sent) < 4600
    assert sent.endswith("Owner message:\nMake it shorter.")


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
    rig.viewer = ViewerApp(lambda: enabled, token=rig.token, origin=ORIGIN, chat=_chat(days))
    opened = rig.call("GET", "/api/chat")
    assert opened.body["thread"] == manual
    assert opened.body["days"] == [today.isoformat(), yesterday.isoformat()]
    assert rig.call("POST", "/api/chat", {"text": "Continue here."}).body == {
        "queued": False,
        "pending": True,
        "thread": manual,
    }
    assert desktop.sent == [(manual, "Continue here.")]


def _native_rollout(
    home: Path, checkout: Path, day: date, *, variant: str = "exact"
) -> tuple[str, Path]:
    thread, path = _rollout(home, checkout, day, 1)
    header = json.loads(path.read_bytes().splitlines()[0])
    turn = str(UUID(int=2))
    automation = "synthetic-workflow"
    root = str(
        home / "automations" / ("another-workflow" if variant == "wrong_automation" else automation)
    )
    if os.name == "nt":
        root = "\\\\?\\" + root
    settings = {
        "type": "thread_settings_applied",
        "thread_id": thread,
        "thread_settings": {"runtime_workspace_roots": [str(checkout), root]},
    }
    started = {
        "type": "task_started",
        "turn_id": turn,
        "root_turn_id": turn,
        "turn_attribution": {
            "turn_id": turn,
            "root_turn_id": turn,
            "parent_turn_id": None,
            "initiating_agent_path": None,
            "turn_trigger": ("automation_cron_scheduled" if variant != "manual_turn" else "user"),
        },
    }
    marker = (
        morning_marker(day)
        if variant != "unrelated_prompt"
        else f"Unrelated automation mentioning {morning_marker(day)}"
    )
    native = {
        "name": "automation_update" if variant != "unrelated_tool" else "another_tool",
        "namespace": "codex_app",
        "id": "native-item",
        "output": (
            f"Automation: Synthetic workflow\nAutomation ID: {automation}\n"
            f"Automation memory: $CODEX_HOME/automations/{automation}/memory.md\n"
            f"Last run: none\n\n{marker}\nPrivate synthetic prompt."
        ),
    }
    rows = [
        header,
        {"type": "event_msg", "payload": settings},
        {"type": "event_msg", "payload": started},
        _message("developer", "Synthetic developer instructions."),
        _message("user", "<environment_context>\nSynthetic environment metadata."),
    ]
    if variant == "late_assistant":
        rows.append(_message("assistant", "Already responding."))
    elif variant == "late_tool":
        rows.append({"type": "response_item", "payload": {"type": "function_call"}})
    rows.extend(
        [
            {
                "type": "response_item",
                "payload": {
                    **native,
                    "type": "function_call_output",
                    "internal_chat_message_metadata_passthrough": {"turn_id": turn},
                },
            },
            {
                "type": "event_msg",
                "payload": {
                    "type": "item_completed",
                    "thread_id": thread if variant != "wrong_thread" else str(UUID(int=9)),
                    "turn_id": turn if variant != "wrong_turn" else str(UUID(int=9)),
                    "item": {**native, "type": "FunctionCallOutput"},
                },
            },
            _message("assistant", "Ready for the morning pass."),
        ]
    )
    path.write_bytes(b"".join(json.dumps(row).encode() + b"\n" for row in rows))
    return thread, path


def test_day_chat_recognises_a_native_scheduled_prompt_without_showing_it(
    rig: Rig, tmp_path: Path
) -> None:
    checkout, home = tmp_path / "checkout", tmp_path / "separate Codex home"
    day = rig.clock.now().date()
    thread, _ = _native_rollout(home, checkout, day)
    days = DayChats(checkout, Desktop(home))
    rig.viewer = ViewerApp(
        lambda: rig.app.context,
        token=rig.token,
        origin=ORIGIN,
        policy=rig.policy,
        chat=_chat(days),
    )

    opened = rig.call("GET", "/api/chat")
    assert opened.status == 200
    assert opened.body["thread"] == thread
    assert registry(rig.app.context) == {day: thread}
    assert [item["text"] for item in opened.body["items"]] == ["Ready for the morning pass."]


@pytest.mark.parametrize(
    "variant",
    [
        "wrong_thread",
        "wrong_turn",
        "wrong_automation",
        "manual_turn",
        "unrelated_tool",
        "unrelated_prompt",
        "late_assistant",
        "late_tool",
    ],
)
def test_day_chat_does_not_adopt_unbound_or_late_native_prompt_results(
    rig: Rig, tmp_path: Path, variant: str
) -> None:
    checkout, home = tmp_path / "checkout", tmp_path / "codex"
    day = rig.clock.now().date()
    _native_rollout(home, checkout, day, variant=variant)

    assert DayChats(checkout, Desktop(home)).resolve(rig.app.context, day, ZoneInfo("UTC")) is None
    assert registry(rig.app.context) == {}


STATIC = Path(__file__).parents[2] / "src" / "chamberlain" / "surface" / "viewer" / "static"


class Creating(Desktop):
    """`create_chat` writes the rollout `codex exec` would, with exec provenance."""

    def __init__(self, home: Path, clock: Clock, *, opener: str | None = None) -> None:
        super().__init__(home)
        self.clock = clock
        self.created: list[str] = []
        self.wrong_opener = opener

    def create_chat(self, cwd: Path, prompt: str) -> str:
        self.created.append(prompt)
        now = self.clock.now()
        ident = str(UUID(int=900 + len(self.created)))
        file = self.home / "sessions" / f"rollout-{now:%Y-%m-%dT%H-%M-%S}-{ident}.jsonl"
        file.parent.mkdir(exist_ok=True, parents=True)
        meta = {
            "id": ident,
            "cwd": str(cwd),
            "timestamp": now.isoformat(),
            "source": "exec",
            "originator": "codex_exec",
        }
        rows = [
            {"type": "session_meta", "payload": meta},
            _message("user", self.wrong_opener or prompt),
        ]
        file.write_bytes(b"".join(json.dumps(row).encode() + b"\n" for row in rows))
        return ident


def _first_message_viewer(rig: Rig, days: DayChats) -> ViewerApp:
    enabled = replace(rig.app.context, dispatch_passes=True)
    return ViewerApp(lambda: enabled, token=rig.token, origin=ORIGIN, chat=_chat(days))


def test_first_chat_message_creates_the_day_chat_once_and_queues_into_it(
    rig: Rig, tmp_path: Path
) -> None:
    checkout = tmp_path / "checkout"
    desktop = Creating(tmp_path / "codex", rig.clock)
    rig.viewer = _first_message_viewer(rig, DayChats(checkout, desktop))
    today = rig.clock.now().date()
    assert rig.call("GET", "/api/chat").body["thread"] is None
    assert rig.call("POST", "/api/chat", {"text": "Hello"}).body["pending"] is True
    assert len(desktop.created) == 1
    assert manual_marker(today) in desktop.created[0].splitlines()
    opened = rig.call("GET", "/api/chat").body
    created = str(UUID(int=901))
    assert opened["thread"] == created
    assert desktop.sent == [(created, "Hello")]
    assert rig.call("POST", "/api/chat", {"text": "Again"}).body["thread"] == created
    assert len(desktop.created) == 1
    assert desktop.sent[-1] == (created, "Again")


def test_a_created_chat_the_day_cannot_find_queues_nothing(rig: Rig, tmp_path: Path) -> None:
    checkout = tmp_path / "checkout"
    desktop = Creating(tmp_path / "codex", rig.clock, opener="Some other opening line")
    rig.viewer = _first_message_viewer(rig, DayChats(checkout, desktop))
    rig.call("POST", "/api/chat", {"text": "Hello"})
    shown = rig.call("GET", "/api/chat").body
    assert shown["thread"] is None
    assert shown["delivery"]["state"] == "failed"
    assert "does not recognise" in shown["delivery"]["message"]
    assert desktop.sent == []
