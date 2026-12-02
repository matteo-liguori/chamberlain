"""Starting the viewer: bind loopback, make the token, open the page.

Contract: docs/contracts/05-grants.md (G-17, G-18). The server is the standard library's
single-threaded WSGI server bound to 127.0.0.1 on a random port; there is no option to bind
anything else. The token is created here (a replacement after a self-restart, 07 A-41, takes
the port and the token of the viewer it replaces instead), kept in memory and in
`run/viewer.token`, and is handed only to the browser through the URL fragment, which is never
sent to the server or
printed. The store is opened in the thread that serves, because SQLite connections stay in
the thread that made them.
"""

import contextlib
import socket
import socketserver
import time
import webbrowser
from collections.abc import Callable
from pathlib import Path
from threading import Thread, Timer
from typing import Any, TextIO
from wsgiref.simple_server import WSGIRequestHandler, WSGIServer, make_server

from chamberlain.app.context import Context
from chamberlain.app.core import App
from chamberlain.connections import load_connections, open_app, policy_of
from chamberlain.connectors.thunderbird.native_host import private_directory
from chamberlain.dataroot import refuse_inside_checkout, rehearsal_info
from chamberlain.ports.clock import Clock, SystemClock
from chamberlain.surface.agent.runtime import show_desktop
from chamberlain.surface.viewer import presence
from chamberlain.surface.viewer.app import ViewerApp
from chamberlain.surface.viewer.dictation_api import TRANSCRIBE_PATH, DictationAPI, local_engine
from chamberlain.surface.viewer.restart import Activity, SelfRestart
from chamberlain.writes.confirm import create_token, resume_token
from chamberlain.writes.models import WritePolicy

BIND_ADDRESS = "127.0.0.1"
REQUEST_TIMEOUT_SECONDS = 10
TOKEN_FILE = "viewer.token"
BIND_WAIT_SECONDS = 10.0
"""A replacement viewer retries its port this long: the viewer it replaces may still be
letting go of it."""

AppFactory = Callable[[], App]
Opener = Callable[[str], object]


class _Server(WSGIServer):
    """Binds without the reverse-DNS lookup `HTTPServer.server_bind` does (slow on Windows)."""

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
        """Serve a recording on its own thread; everything else, in turn, on the serving one.

        The store belongs to the serving thread, so only the transcribe request, which never
        touches it, moves off it: a minute of transcription then cannot stall the page or the
        chat polling. If the request line cannot be read in time, serve it in turn as before.
        """
        if _is_transcribe(request):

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


def _is_transcribe(request: Any) -> bool:
    try:
        request.settimeout(REQUEST_TIMEOUT_SECONDS)
        head = request.recv(len(_TRANSCRIBE_LINE), socket.MSG_PEEK)
    except OSError:
        return False
    return bytes(head) == _TRANSCRIBE_LINE


_TRANSCRIBE_LINE = f"POST {TRANSCRIBE_PATH} ".encode("ascii")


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
    ) -> None:
        self._server = server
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
        app = self._open_app()
        expiry: Timer | None = None

        def current_context() -> Context:
            app.require_active()
            return app.context

        try:
            info = rehearsal_info(self._data_root, clock=app.context.clock)
            activity = Activity()
            viewer_app = ViewerApp(
                current_context,
                token=self._token,
                origin=self.origin,
                policy=self._policy,
                dictation=DictationAPI(local_engine(self._data_root, activity.wrap)),
                restart=self._restart,
                activity=activity,
            )
            self._server.set_app(viewer_app)
            if isinstance(self._server, _Server):
                self._server.on_idle = lambda: self._idle(viewer_app)
                self._server.activity = activity
            if info is not None:
                seconds = (info.expires_at - app.context.clock.now()).total_seconds()
                expiry = Timer(max(0.0, seconds), self.shutdown)
                expiry.daemon = True
                expiry.start()
            self._server.serve_forever(poll_interval=0.2)
        finally:
            if expiry is not None:
                expiry.cancel()
            app.close()

    def _idle(self, viewer_app: ViewerApp) -> None:
        """Between requests, on the serving thread: audit what other threads queued, and hand
        over to a replacement when the code is out of date and nothing is running."""
        viewer_app.write_refusals()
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
    bind_wait: float = BIND_WAIT_SECONDS,
) -> Viewer:
    """Bind, create the token and open the page; the caller then calls `serve_forever`.

    `resume` is the replacement of a viewer that handed over (A-41): it takes `port` and the
    token in `run/viewer.token`, and opens nothing, because the window is still open. If it
    cannot have both it starts as a normal viewer on a free port and opens the window.

    The app is built by `connections.open_app`, so the viewer runs on the configured write
    policy, schedules and update check. Without `policy` the profile's own is used.
    """
    refuse_inside_checkout(data_root)
    rehearsal = rehearsal_info(data_root, clock=clock or SystemClock())
    if policy is None and app_factory is None:
        policy = policy_of(load_connections(data_root))
    server: WSGIServer | None = None
    token: str | None = (
        resume_token(data_root, restrict=private_directory) if resume and port else None
    )
    if token is not None:
        server = _bind_waiting(port, bind_wait)
    resumed = server is not None
    if server is None:
        server = _bind(0 if resume else port)
        token = create_token(data_root, restrict=private_directory)
        open_browser = open_browser or resume
    assert token is not None
    if restart is None and _restarts_itself(rehearsal, opener, app_factory):
        restart = SelfRestart(data_root)

    def configured_app() -> App:
        return open_app(data_root, clock=clock)

    viewer = Viewer(server, data_root, token, app_factory or configured_app, policy, restart)
    presence.record(data_root, viewer.port, same_token=resumed)
    if out is not None and not print_url:
        out.write(f"Viewer: {viewer.url}\n")
    show = opener or (webbrowser.open if rehearsal else presence.window_opener(data_root))
    opened = open_browser and bool(show(viewer.url_with_token))
    if (
        opened
        and rehearsal is None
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


def _restarts_itself(
    rehearsal: object, opener: Opener | None, app_factory: AppFactory | None
) -> bool:
    """Not a rehearsal (it expires on its own) and not a test's viewer (an injected opener or
    app): those restart only when given a `SelfRestart`."""
    return rehearsal is None and opener is None and app_factory is None
