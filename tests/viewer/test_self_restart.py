"""A viewer on old code restarts itself when it is idle and the new code loads, on the same port
with the same token (07-attention.md A-41)."""

import socket
import threading
from collections.abc import Callable
from pathlib import Path

import pytest
from test_day_chat import Desktop, _chat, _rollout
from viewer_rig import ORIGIN, Rig

from chamberlain import codeprint
from chamberlain.surface.agent.days import DayChats
from chamberlain.surface.viewer import presence, restart, server
from chamberlain.surface.viewer.app import ViewerApp
from chamberlain.surface.viewer.restart import Activity, SelfRestart


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


class Passing(Clock):
    """Time that passes between looks, as it does for a viewer left running."""

    def __call__(self) -> float:
        self.now += restart.CHECK_SECONDS
        return self.now


def _restarter(
    root: Path, clock: Clock, *, loads: bool = True, spawned: list[list[str]] | None = None
) -> tuple[SelfRestart, list[str]]:
    tried: list[str] = []

    def preflight() -> bool:
        tried.append("preflight")
        return loads

    made = SelfRestart(
        root,
        stale=lambda: True,
        preflight=preflight,
        spawn=(spawned if spawned is not None else []).append,
        clock=clock,
    )
    return made, tried


def _poll(restarter: SelfRestart, busy: Callable[[], bool]) -> bool:
    """One check, then the next one after a preflight it started has finished."""
    first = restarter.poll(busy)
    probe = restarter._probe
    if probe is None:
        return first
    probe.join(10)
    return restarter.poll(busy)


def test_the_restart_waits_for_a_running_delivery_and_happens_once_idle(
    rig: Rig, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    checkout, home = tmp_path / "checkout", tmp_path / "codex"
    _rollout(home, checkout, rig.clock.now().date(), 1)
    held: list[Callable[[], None]] = []
    clock, activity = Clock(), Activity()
    restarter, tried = _restarter(rig.app.context.data_root, clock)
    rig.viewer = ViewerApp(
        lambda: rig.app.context,
        token=rig.token,
        origin=ORIGIN,
        chat=_chat(DayChats(checkout, Desktop(home)), spawn=held.append, activity=activity),
        restart=restarter,
        activity=activity,
    )
    assert rig.call("POST", "/api/chat", {"text": "Hello"}).status == 200

    assert restarter.poll(rig.viewer.busy) is False
    note = rig.call("GET", "/api/report").body["restart_needed"]
    assert "will restart itself once the work it is doing has finished" in note
    assert tried == [], "no preflight while work runs"

    held[0]()  # the delivery finishes
    clock.now += restart.CHECK_SECONDS
    assert _poll(restarter, rig.viewer.busy) is True
    assert tried == ["preflight"]


def test_a_failing_preflight_keeps_the_old_viewer_serving_and_says_so(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock = Clock()
    restarter, tried = _restarter(rig.app.context.data_root, clock, loads=False)
    rig.viewer = ViewerApp(
        lambda: rig.app.context, token=rig.token, origin=ORIGIN, restart=restarter
    )
    assert _poll(restarter, rig.viewer.busy) is False
    report = rig.call("GET", "/api/report").body
    assert "could not be loaded, so the old viewer is still running" in report["restart_needed"]
    # No hand-over is coming, so a refused connection must read as a real failure.
    assert report["restart_expected"] is False
    assert "restart_expected" not in rig.call("POST", "/api/presence", {}).body

    for _ in range(3):  # checked again and again, but the new code is tried only now and then
        clock.now += restart.CHECK_SECONDS
        assert restarter.poll(rig.viewer.busy) is False
    assert tried == ["preflight"]
    clock.now += restart.RETRY_SECONDS
    _poll(restarter, rig.viewer.busy)
    assert tried == ["preflight", "preflight"]


def test_a_slow_preflight_does_not_hold_up_the_serving_thread(tmp_path: Path) -> None:
    release, clock = threading.Event(), Clock()
    restarter = SelfRestart(
        tmp_path, stale=lambda: True, preflight=lambda: release.wait(10), clock=clock
    )
    assert restarter.poll(lambda: False) is False  # returns at once, the check runs apart
    assert restarter.poll(lambda: False) is False, "still checking"
    release.set()
    assert restarter._probe is not None
    restarter._probe.join(10)
    assert restarter.poll(lambda: True) is False, "loads, but work started meanwhile"
    assert restarter.poll(lambda: False) is False, "every page has not yet been told"
    clock.now += restart.ANNOUNCE_SECONDS
    assert restarter.poll(lambda: False) is True


def test_the_preflight_judges_the_new_code_by_a_real_process() -> None:
    import sys

    assert restart.preflight([sys.executable, "-c", "pass"]) is True
    assert restart.preflight([sys.executable, "-c", "import no_such_module_here"]) is False
    assert restart.preflight([sys.executable, "-c", "while True: pass"], timeout=0.5) is False


def test_the_replacement_keeps_the_port_and_token_and_opens_no_window(tmp_path: Path) -> None:
    root = tmp_path / "data"
    spawned: list[list[str]] = []
    old = server.launch(
        root, opener=lambda url: True, restart=_restarter(root, Passing(), spawned=spawned)[0]
    )
    token = (root / "run" / "viewer.token").read_text(encoding="utf-8")
    port = old.port
    presence.mark_page_seen(root)

    thread = threading.Thread(target=old.serve_forever)
    thread.start()
    thread.join(10)  # the idle hook sees stale code, nothing busy, and stops the server
    assert not thread.is_alive()
    old.close()
    assert spawned[0][-5:] == ["viewer", "--port", str(port), "--no-open", "--resume-token"]
    assert (root / "run" / "viewer.token").read_text(encoding="utf-8") == token
    assert (root / "run" / presence.STATE_FILE).exists(), "presence stays for the open window"

    opened: list[str] = []
    new = server.launch(
        root, port=port, resume=True, open_browser=False, opener=lambda url: opened.append(url)
    )
    try:
        assert new.port == port
        assert new.url_with_token.endswith("#token=" + token)
        assert opened == []
        assert (root / "run" / "viewer.token").read_text(encoding="utf-8") == token
        assert presence.page_alive(root), "the open window is still the viewer's window"
    finally:
        new.close()


def test_a_replacement_that_cannot_get_the_port_starts_normally_and_opens_the_window(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "data"
    first = server.launch(root, open_browser=False)
    old_token = (root / "run" / "viewer.token").read_text(encoding="utf-8")
    taken = socket.socket()
    taken.bind(("127.0.0.1", 0))
    taken.listen()
    port = taken.getsockname()[1]
    real_bind = server._bind

    def refuse(wanted: int) -> object:
        if wanted == port:
            raise OSError("in use")
        return real_bind(wanted)

    opened: list[str] = []
    monkeypatch.setattr(server, "_bind", refuse)
    try:
        new = server.launch(
            root,
            port=port,
            resume=True,
            open_browser=False,
            opener=lambda url: opened.append(url) or True,
            bind_wait=0.3,
        )
    finally:
        taken.close()
        first.close()
    try:
        assert new.port != port
        assert len(opened) == 1
        assert opened[0].startswith(new.origin)
        assert "#token=" + old_token not in opened[0]
    finally:
        new.close()


def test_the_page_reads_the_header_the_server_sends(rig: Rig) -> None:
    from pathlib import Path as P

    rig.call("GET", "/api/startup")
    assert rig.last_headers[codeprint.CODE_HEADER] == codeprint.started_id()
    page = (P(server.__file__).parent / "static" / "page.js").read_text(encoding="utf-8")
    assert codeprint.CODE_HEADER in page
