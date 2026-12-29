"""Starting the viewer: bind loopback, make the token, open the page.

The server is the standard library's
single-threaded WSGI server bound to 127.0.0.1 on a random port; there is no option to bind
anything else. The token is created here (a replacement after a self-restart, 07 A-41, takes
the port and the token of the viewer it replaces instead), kept in memory and in
`run/viewer.token`, and is handed only to the browser through the URL fragment, which is
never sent to the server or printed, except by `--print-url` for an agent's own browser (G-18).
The store is opened in the thread that serves, because SQLite connections stay in the thread
that made them.
"""

import contextlib
import socket
import socketserver
import sys
import time
from collections.abc import Callable
from pathlib import Path
from threading import Thread
from typing import Any, TextIO
from wsgiref.simple_server import WSGIRequestHandler, WSGIServer, make_server

from chamberlain.app.core import App
from chamberlain.connections.load import load_connections
from chamberlain.connectors.thunderbird.native_host import private_directory
from chamberlain.dataroot import refuse_inside_checkout
from chamberlain.ports.clock import Clock
from chamberlain.safety.approvals import TOKEN_FILE, create_token, resume_token
from chamberlain.schema.errors import ChamberlainError, ErrorCode
from chamberlain.surface.agent.runtime import show_desktop
from chamberlain.surface.viewer import presence
from chamberlain.surface.viewer.app import ViewerApp
from chamberlain.surface.viewer.devices_api import FILE as DEVICES_FILE
from chamberlain.surface.viewer.devices_api import Devices
from chamberlain.surface.viewer.dictation_api import TRANSCRIBE_PATH, DictationAPI, local_engine
from chamberlain.surface.viewer.read_aloud_api import (
    SPEAK_PATH,
    ReadAloudAPI,
    external_voice,
    local_voice,
)
from chamberlain.surface.viewer.restart import Activity, SelfRestart
from chamberlain.wiring.router import policy_of
from chamberlain.wiring.startup import open_app
from chamberlain.writes.models import WritePolicy

BIND_ADDRESS = "127.0.0.1"
REQUEST_TIMEOUT_SECONDS = 10
BIND_WAIT_SECONDS = 10.0
"""A replacement viewer retries its port this long: the viewer it replaces may still be
letting go of it."""

AppFactory = Callable[[], App]
Opener = Callable[[str], object]


class _Server(WSGIServer):
    """Binds without the reverse-DNS lookup `HTTPServer.server_bind` does (slow on Windows)."""

    allow_reuse_address = sys.platform != "win32"
    """On Windows it would let a second viewer take the fixed port while the first still serves
    it, and each request would reach either one."""
    request_queue_size = 128
    """Connections that may wait their turn. A page asks for all its files at once; the library's
    5 turned some away, which Tailscale reports as a 502 and leaves the page without them."""
    on_idle: Callable[[], None] | None = None
    activity: Activity | None = None

    def server_bind(self) -> None:
        socketserver.TCPServer.server_bind(self)
        host, port = self.server_address[:2]
        self.server_name = str(host)
        self.server_port = int(port)
        self.setup_environ()

    def service_actions(self) -> None:
        """Runs on the serving thread between requests: write what other threads queued."""
        if self.on_idle is not None:
            self.on_idle()

    def process_request(self, request: Any, client_address: Any) -> None:
        """Serve speech work on its own thread; everything else, in turn, on the serving one.

        The store belongs to the serving thread, so only transcribing a recording and speaking
        a passage, which never touch it, move off it: a slow one then cannot stall the page or
        the chat polling. If the request line cannot be read in time, serve it in turn as before.
        """
        if _is_speech(request):

            def serve() -> None:
                self._serve_apart(request, client_address)

            if self.activity is not None:
                serve = self.activity.wrap(serve)
            Thread(target=serve, daemon=True).start()
        else:
            super().process_request(request, client_address)

    def _serve_apart(self, request: Any, client_address: Any) -> None:
        try:
            self.finish_request(request, client_address)
        except Exception:
            self.handle_error(request, client_address)
        finally:
            self.shutdown_request(request)


def _is_speech(request: Any) -> bool:
    try:
        request.settimeout(REQUEST_TIMEOUT_SECONDS)
        head = request.recv(max(map(len, _SPEECH_LINES)), socket.MSG_PEEK)
    except OSError:
        return False
    return bytes(head).startswith(_SPEECH_LINES)


_SPEECH_LINES = tuple(f"POST {path} ".encode("ascii") for path in (TRANSCRIBE_PATH, SPEAK_PATH))


class _Handler(WSGIRequestHandler):
    timeout = REQUEST_TIMEOUT_SECONDS

    def log_message(self, format: str, *args: object) -> None:
        """No access log: request lines can carry handles, and nothing needs them."""

    def address_string(self) -> str:
        return self.client_address[0]


class Viewer:
    """A bound viewer, not yet serving."""

    def __init__(
        self,
        server: WSGIServer,
        data_root: Path,
        token: str,
        open_app: AppFactory,
        policy: WritePolicy | None,
        restart: SelfRestart | None = None,
        tailnet: str | None = None,
    ) -> None:
        self._server = server
        self._tailnet = tailnet
        self._restart = restart
        self._handing_over = False
        self._data_root = data_root
        self._token = token
        self._open_app = open_app
        self._policy = policy
        self.port = int(server.server_address[1])
        self.origin = f"http://{BIND_ADDRESS}:{self.port}"

    @property
    def url(self) -> str:
        """The address to show. It carries no token."""
        return self.origin + "/"

    @property
    def url_with_token(self) -> str:
        """For the browser only: the token travels in the fragment, which is never sent."""
        return f"{self.origin}/#token={self._token}"

    def serve_forever(self) -> None:
        """Serve until `shutdown`. Opens the store in this thread and closes it afterwards."""
        apps = [self._open_app()]  # reopened when the owner switches the pass agent
        try:
            activity = Activity()
            viewer_app = ViewerApp(
                lambda: apps[0].context,
                token=self._token,
                origin=self.origin,
                policy=self._policy,
                dictation=DictationAPI(local_engine(self._data_root, activity.wrap)),
                read_aloud=ReadAloudAPI(
                    local_voice(self._data_root, activity.wrap), external_voice(self._data_root)
                ),
                restart=self._restart,
                activity=activity,
                devices=Devices(
                    self._data_root / "run" / DEVICES_FILE, self._tailnet, presence.system_seconds
                ),
            )
            self._server.set_app(viewer_app)
            if isinstance(self._server, _Server):
                self._server.on_idle = lambda: self._idle(viewer_app, apps)
                self._server.activity = activity
            self._server.serve_forever(poll_interval=0.2)
        finally:
            apps[0].close()

    def _idle(self, viewer_app: ViewerApp, apps: list[App]) -> None:
        """Between requests, on the serving thread: audit what other threads queued, reopen the
        store after an agent switch (the app reads the agent from the profile when it opens),
        and hand over to a replacement when the code is out of date and nothing is running."""
        viewer_app.write_refusals()
        if viewer_app.agent_switched:
            viewer_app.agent_switched = False
            old, apps[0] = apps[0], self._open_app()
            old.close()
        server = self._server
        if self._restart is None or self._handing_over or not isinstance(server, _Server):
            return
        if self._restart.poll(viewer_app.busy):
            viewer_app.settle()  # nothing runs now, so every finished pass can close its claim
            self._handing_over = True
            # `shutdown` waits for the serving loop, which is this thread: ask from another.
            Thread(target=self.shutdown, daemon=True).start()

    def shutdown(self) -> None:
        self._server.shutdown()

    def close(self) -> None:
        """Release the port and retire the token. When handing over to a replacement, release
        the port only and start the replacement: the token and presence stay as they are, so
        the open window keeps working."""
        self._server.server_close()
        if self._handing_over and self._restart is not None:
            try:
                self._restart.hand_over(self.port)
            except OSError:
                self._handing_over = False  # no replacement started: retire as usual
            else:
                return
        presence.forget(self._data_root)
        with contextlib.suppress(OSError):
            (self._data_root / "run" / TOKEN_FILE).unlink()


def _bind(port: int) -> WSGIServer:
    server = make_server(BIND_ADDRESS, port, _blank, server_class=_Server, handler_class=_Handler)
    if server.address_family != socket.AF_INET or server.server_address[0] != BIND_ADDRESS:
        server.server_close()
        raise OSError("The viewer must listen on 127.0.0.1 only.")
    return server


def _bind_waiting(port: int, wait: float) -> WSGIServer | None:
    """Bind `port`, retrying for up to `wait` seconds; None when it never came free."""
    deadline = time.monotonic() + wait
    while True:
        try:
            return _bind(port)
        except OSError:
            if time.monotonic() >= deadline:
                return None
            time.sleep(0.2)


def _blank(environ: object, start_response: Callable[..., object]) -> list[bytes]:
    start_response("503 Service Unavailable", [("Content-Length", "0")])
    return []


def launch(
    data_root: Path,
    *,
    port: int = 0,
    open_browser: bool = True,
    opener: Opener | None = None,
    out: TextIO | None = None,
    clock: Clock | None = None,
    policy: WritePolicy | None = None,
    app_factory: AppFactory | None = None,
    print_url: bool = False,
    resume: bool = False,
    restart: SelfRestart | None = None,
    restarts_itself: bool = False,
    bind_wait: float = BIND_WAIT_SECONDS,
) -> Viewer:
    """Bind, create the token and open the page; the caller then calls `serve_forever`.

    `resume` is the replacement of a viewer that handed over (A-41): it takes `port` and the
    token in `run/viewer.token`, and opens nothing, because the window is still open. If it
    cannot have both it starts as a normal viewer on a free port and opens the window.

    A viewer restarts itself on new code (A-41) when given a `restart`, or when
    `restarts_itself` is true.

    With `viewer.tailnet_name` set the viewer also answers to that name (for paired devices) and
    listens on `viewer.tailnet_port` unless given a port. It still binds 127.0.0.1 only.

    The app is built by `wiring.startup.open_app`, so the viewer runs on the configured write
    policy, schedules and update check. Without `policy` the profile's own is used.
    """
    refuse_inside_checkout(data_root)
    if policy is None and app_factory is None:
        policy = policy_of(load_connections(data_root))
    settings = load_connections(data_root).viewer
    tailnet = settings.tailnet_name
    server: WSGIServer | None = None
    if tailnet and not port:  # a fixed target for `tailscale serve`
        server = _bind_waiting(settings.tailnet_port, bind_wait)
        if server is None and presence.running_url(data_root) is not None:
            raise ChamberlainError(
                ErrorCode.REQUEST_INVALID, "The viewer is already running for this data folder."
            )
    token: str | None = (
        resume_token(data_root, restrict=private_directory) if resume and port else None
    )
    if token is not None:
        server = _bind_waiting(port, bind_wait)
    resumed = token is not None and server is not None
    if server is None:  # also when another program holds the fixed port: the PC still works
        server = _bind(0 if resume else port)
    if not resumed:
        token = create_token(data_root, restrict=private_directory)
        open_browser = open_browser or resume
    assert token is not None
    if restart is None and restarts_itself:
        restart = SelfRestart(data_root)

    def configured_app() -> App:
        return open_app(data_root, clock=clock)

    viewer = Viewer(
        server, data_root, token, app_factory or configured_app, policy, restart, tailnet
    )
    presence.record(data_root, viewer.port, same_token=resumed)
    if out is not None and not print_url:
        out.write(f"Viewer: {viewer.url}\n")
    show = opener or presence.window_opener(data_root)
    opened = open_browser and bool(show(viewer.url_with_token))
    if (
        opened
        and opener is None
        and app_factory is None
        and load_connections(data_root).tick.agent == "codex"
    ):
        show_desktop()
    if out is not None:
        if print_url:
            # For an agent that has a browser of its own (Claude Code's built-in pane). The
            # token stays in the fragment, as for the system browser; checks are unchanged.
            # One address only, with the token, so nothing can pick a token-less one.
            out.write(
                f"Viewer: {viewer.url_with_token}\n"
                "Open this address in your built-in browser (the viewer pane) if you have one, "
                "otherwise give it to the user. It is for this one run of the viewer. "
                "Press Ctrl+C to stop the viewer.\n"
            )
        elif opened:
            out.write("It has been opened in your browser. Press Ctrl+C here to stop it.\n")
        else:
            out.write(
                "Open that address yourself. The page asks for the viewer token: paste "
                f"the contents of {data_root / 'run' / TOKEN_FILE}. Press Ctrl+C to stop.\n"
            )
    return viewer
