"""The viewer restarts itself when its code is out of date, once it is idle and the new code loads.

Contract: docs/contracts/07-attention.md (A-41). `SelfRestart.poll` is called from the serving
thread between requests. It is throttled; it says "restart now" only when the checkout's code
differs from the code this process started with (`codeprint`), nothing runs in the process
(`busy`, the one answer the viewer gives) and a child process has imported the new code. The
hand-over itself, on the same port with the same token, is in `server.py`.
"""

import logging
import subprocess
import time
from collections.abc import Callable
from pathlib import Path
from threading import Lock, Thread
from typing import Final, Literal

from chamberlain import codeprint
from chamberlain.procflags import NO_WINDOW
from chamberlain.surface.viewer import presence

log = logging.getLogger("chamberlain.viewer.restart")

CHECK_SECONDS: Final = 30.0
RETRY_SECONDS: Final = 300.0
"""A new code that did not load is tried again no sooner than this."""
PREFLIGHT_SECONDS: Final = 60.0
ANNOUNCE_SECONDS: Final = 20.0
"""The viewer hands over no sooner than this after it first knew it was out of date: every page
has then had a heartbeat (15 s) saying a restart is expected, so none sees the gap unannounced."""

RestartState = Literal["waiting", "failed"]
"""What a viewer on old code is doing: waiting for idle, or unable to load the new code."""
Preflight = Callable[[], bool]
Work = Callable[[], None]


class Activity:
    """What is running in this process outside a request: the one thing the restart waits on.

    A background job is counted from `wrap`, on the thread that starts it, until it ends, so
    there is no moment between starting and running when it goes unseen."""

    def __init__(self) -> None:
        self._lock = Lock()
        self._running = 0

    def wrap(self, work: Work) -> Work:
        with self._lock:
            self._running += 1

        def counted() -> None:
            try:
                work()
            finally:
                with self._lock:
                    self._running -= 1

        return counted

    def active(self) -> bool:
        with self._lock:
            return self._running > 0


def preflight(command: list[str] | None = None, *, timeout: float = PREFLIGHT_SECONDS) -> bool:
    """True when the code on disk imports and starts in a fresh process, within `timeout`."""
    command = command or [
        presence.window_python(),
        "-c",
        "import chamberlain.surface.cli as c, chamberlain.surface.viewer.server; c._parser()",
    ]
    try:
        done = subprocess.run(
            command,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=timeout,
            check=False,
            creationflags=NO_WINDOW,
        )
    except (OSError, subprocess.SubprocessError):
        return False
    return done.returncode == 0


class SelfRestart:
    def __init__(
        self,
        data_root: Path,
        *,
        stale: Callable[[], bool] = codeprint.out_of_date,
        preflight: Preflight = preflight,
        spawn: Callable[[list[str]], object] | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._root = data_root
        self._stale = stale
        self._preflight = preflight
        self._spawn = spawn or presence.spawn_detached
        self._clock = clock
        self._next_check = 0.0
        self._retry_at = 0.0
        self._probe: Thread | None = None
        self._since: float | None = None
        self._loads: bool | None = None
        self.state: RestartState | None = "waiting" if stale() else None

    def note(self) -> str | None:
        """For the owner: what the viewer says about its restart, or None when code is current."""
        if self.state == "waiting":
            return (
                "Chamberlain was updated after the viewer started. The viewer will restart "
                "itself once the work it is doing has finished."
            )
        if self.state == "failed":
            return (
                "Chamberlain was updated, but the new code could not be loaded, so the old "
                "viewer is still running. Close the viewer and start it again "
                "(`chamberlain viewer`) once the update is fixed."
            )
        return None

    def poll(self, busy: Callable[[], bool]) -> bool:
        """True when the viewer should hand over now. Cheap between checks.

        The preflight takes seconds, so it runs on a thread of its own and `poll` reads its
        outcome on a later call. It is not counted in the `Activity`: it is only a check, it
        loses no work if the process stops, and counting it would make `busy` true for as long
        as it runs, so the viewer would wait on its own check."""
        if self._probe is not None:
            if self._probe.is_alive():
                return False
            self._probe = None
        if self._loads is not None and self.state == "waiting":
            if not self._loads:
                self._loads = None
                log.warning("the updated code did not load; the viewer keeps running the old code")
                self.state = "failed"
                self._retry_at = self._clock() + RETRY_SECONDS
                return False
            if not busy() and self._clock() - (self._since or 0.0) >= ANNOUNCE_SECONDS:
                return True
            # It loads but work is running: keep the answer, and look again at the next check.
        now = self._clock()
        if now < self._next_check:
            return False
        self._next_check = now + CHECK_SECONDS
        if not self._stale():
            self.state = None
            self._loads = None
            self._since = None
            return False
        self.state = "waiting"
        if self._since is None:
            self._since = now
        if busy():
            return False
        if now < self._retry_at:
            self.state = "failed"
            return False
        self._probe = Thread(target=self._run_preflight, daemon=True)
        self._probe.start()
        return False

    def _run_preflight(self) -> None:
        try:
            self._loads = self._preflight()
        except Exception:
            log.exception("the preflight of the updated code failed")
            self._loads = False

    def hand_over(self, port: int) -> None:
        """Start the replacement. The caller has released the port and keeps the token."""
        presence.mark_handing_over(self._root)
        self._spawn(presence.replacement_command(self._root, port))
