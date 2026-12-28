"""The viewer's WSGI application: one gate in front of the shell, the views and the confirmations.

A request is one of two things:

- the shell: `GET /`, `/icon.svg`, `/manifest.json` and `GET /static/*.js|*.css`
  (`STATIC_FILES`). They hold no records, so they need no token, but they still need a loopback
  peer and the viewer's own Host (a rebinding page gets 403).
- every `/api/...` request: a row of `ViewerApp._routes`, the index of the viewer's API.
  To add a route, write a handler `handler(request) -> dict` (see `routes.py`) in the module that
  owns the feature and add one row there. A path with no row is a 404.

Every API request carries the token in `X-Chamberlain-Token`; a POST also needs the viewer's own
Origin and a JSON body (a row may name other body types). A failure is a 403 (or 405 or 415) and,
for the API, an audit row.

With `viewer.tailnet_name` set there are two sides, told apart by the Host header: the loopback
address, which takes the per-launch token and `http://127.0.0.1:<port>` as Origin, and the tailnet
name (reached through `tailscale serve`), which takes a paired device's key and
`https://<name>` as Origin. Neither side accepts the other's credential.
"""

import contextlib
import gzip
import hashlib
import hmac
import json
import queue
import re
import threading
from collections.abc import Callable, Iterable, Mapping
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs

from chamberlain import codeprint
from chamberlain.app.context import Context
from chamberlain.dataroot import checkout_root
from chamberlain.domain.canonical import sha256_text
from chamberlain.runs.notifications import pending_owner_passes
from chamberlain.schema.errors import ChamberlainError, ErrorCategory, ErrorCode
from chamberlain.surface.agent.codex import CodexAdapter, open_link
from chamberlain.surface.agent.days import DayChats
from chamberlain.surface.viewer import (
    actions_api,
    chat_api,
    complex_api,
    devices_api,
    dictation_api,
    grants_api,
    mail_api,
    owner_api,
    preferences_api,
    presence,
    read_aloud_api,
    read_api,
    report_api,
    requests_api,
    schedule_api,
    signin_api,
)
from chamberlain.surface.viewer.gate import (
    JSON_TYPES,
    SECURITY_HEADERS,
    TOKEN_HEADER,
    Refusal,
    check_api,
    check_basics,
    header,
)
from chamberlain.surface.viewer.restart import Activity, SelfRestart
from chamberlain.surface.viewer.routes import (
    ACTION,
    CARD,
    GRANT,
    LOCAL_EVENT,
    MAX_BODY,
    MESSAGE,
    Request,
    Route,
    find,
    route,
)
from chamberlain.writes.held import count_standalone_for_pass
from chamberlain.writes.models import WritePolicy

REJECT_ACTOR = "system:viewer"
STATIC_DIR = Path(__file__).parent / "static"
STATIC_FILES: dict[str, tuple[str, str]] = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/index.html": ("index.html", "text/html; charset=utf-8"),
    "/static/page.js": ("page.js", "text/javascript; charset=utf-8"),
    "/static/chat.js": ("chat.js", "text/javascript; charset=utf-8"),
    "/static/update.js": ("update.js", "text/javascript; charset=utf-8"),
    "/static/dictation.js": ("dictation.js", "text/javascript; charset=utf-8"),
    "/static/devices.js": ("devices.js", "text/javascript; charset=utf-8"),
    "/static/scan.js": ("scan.js", "text/javascript; charset=utf-8"),
    "/static/readaloud.js": ("readaloud.js", "text/javascript; charset=utf-8"),
    "/static/page.css": ("page.css", "text/css; charset=utf-8"),
    "/static/vendor/temml.min.js": ("vendor/temml.min.js", "text/javascript; charset=utf-8"),
    "/static/vendor/jsQR.js": ("vendor/jsQR.js", "text/javascript; charset=utf-8"),
    "/static/markdown.js": ("markdown.js", "text/javascript; charset=utf-8"),
    "/static/calendar.js": ("calendar.js", "text/javascript; charset=utf-8"),
    "/static/calendar.css": ("calendar.css", "text/css; charset=utf-8"),
    "/static/complex.js": ("complex.js", "text/javascript; charset=utf-8"),
    "/static/report.js": ("report.js", "text/javascript; charset=utf-8"),
    "/static/message.js": ("message.js", "text/javascript; charset=utf-8"),
    "/static/message.css": ("message.css", "text/css; charset=utf-8"),
    "/static/owner.js": ("owner.js", "text/javascript; charset=utf-8"),
    "/static/owner.css": ("owner.css", "text/css; charset=utf-8"),
    "/static/report.css": ("report.css", "text/css; charset=utf-8"),
    "/static/phone.css": ("phone.css", "text/css; charset=utf-8"),
    "/static/theme.js": ("theme.js", "text/javascript; charset=utf-8"),
    "/icon.svg": ("icon.svg", "image/svg+xml"),
    "/manifest.json": ("manifest.json", "application/manifest+json"),
}
_NOT_AUDITED = frozenset(
    {"/api/presence", dictation_api.TRANSCRIBE_PATH, read_aloud_api.SPEAK_PATH}
)
"""POSTs that change nothing, or that run off the serving thread, so a device's use of them is
not written to the audit log; every other POST from a paired device is."""
_SAFE_PATH = re.compile(r"^/api/[A-Za-z0-9_/.-]{0,70}$")
_REASONS = {
    200: "OK",
    400: "Bad Request",
    403: "Forbidden",
    404: "Not Found",
    405: "Method Not Allowed",
    409: "Conflict",
    413: "Payload Too Large",
    415: "Unsupported Media Type",
}

StartResponse = Callable[..., object]


class ViewerApp:
    """Implements WSGI. One instance serves one launch (one token, one origin)."""

    def __init__(
        self,
        context: Callable[[], Context],
        *,
        token: str,
        origin: str,
        policy: WritePolicy | None = None,
        now: Callable[[], float] = presence.system_seconds,
        chat: chat_api.ChatAPI | None = None,
        passes: schedule_api.ManualPasses | None = None,
        dictation: dictation_api.DictationAPI | None = None,
        read_aloud: read_aloud_api.ReadAloudAPI | None = None,
        restart: SelfRestart | None = None,
        activity: Activity | None = None,
        sign_ins: signin_api.SignIns | None = None,
        devices: devices_api.Devices | None = None,
    ) -> None:
        self._context = context
        self._now = now
        self._token = token
        self._origin = origin
        self._host = origin.split("://", 1)[-1]
        self._devices = devices or devices_api.Devices.off()
        self._tailnet = self._devices.tailnet
        self._hosts = {self._host, *([self._tailnet] if self._tailnet else [])}
        self._zone = "UTC" if policy is None else policy.zone
        self.activity = activity or Activity()
        self._chat = chat or chat_api.ChatAPI(
            DayChats(checkout_root(), CodexAdapter(), opener=open_link), activity=self.activity
        )
        self._passes = passes or schedule_api.ManualPasses(self._chat.days, activity=self.activity)
        self._dictation = dictation or dictation_api.DictationAPI(None)
        self._read_aloud = read_aloud or read_aloud_api.ReadAloudAPI(None)
        self._sign_ins = sign_ins or signin_api.SignIns(activity=self.activity)
        self._home = threading.get_ident()
        self._refused: queue.SimpleQueue[tuple[str, str]] = queue.SimpleQueue()
        self._policy = policy
        self._restart = restart
        self.agent_switched = False
        """Set when the owner chose another pass agent: the server reopens the store between
        requests, so every later request runs with the new agent."""
        self._table = self._routes()

    # --- the API ----------------------------------------------------------------------

    def _routes(self) -> list[Route]:
        """The viewer's API: one row per method and path, handled by the module of its feature.
        A handler that needs the viewer's own state is a method of this class."""
        owner = rf"/api/owner/(?P<handle>{ACTION}|{GRANT})"
        return [
            # start-up, the front page, the day's chat and the page's heartbeat
            route("GET", "/api/startup", read_api.startup),
            route("POST", "/api/preferences", preferences_api.save),
            route("POST", "/api/agent", self._switch_agent),
            route("GET", "/api/report", self._report),
            route("GET", "/api/chat", self._chat_read),
            route("POST", "/api/chat", self._chat_post),
            route("POST", "/api/presence", self._presence),
            # signing a source in again
            route("POST", signin_api.SIGN_IN_PATH, self._sign_ins.start),
            # devices on the owner's tailnet: pairing is the one route a keyless device may call
            route("GET", "/api/devices", self._devices.listing),
            route("POST", "/api/devices/pair", self._devices.start),
            route(
                "POST",
                rf"/api/devices/(?P<device>{devices_api.DEVICE})/revoke",
                self._devices.revoke,
            ),
            route("POST", devices_api.PAIR_PATH, self._devices.finish, needs_key=False),
            # read-only views
            route("GET", "/api/uncertain", read_api.uncertain),
            route("GET", "/api/calendar", read_api.calendar),
            route("GET", "/api/reports", read_api.reports_of_day),
            route("GET", "/api/cards", read_api.cards),
            route("GET", "/api/timeline", read_api.timeline),
            # one email read in full, and its attachments, in memory only
            route("GET", rf"/api/message/(?P<handle>{MESSAGE})", mail_api.message),
            route("GET", rf"/api/message/(?P<handle>{MESSAGE})/attachment", mail_api.attachment),
            # Run now and Run again on the report, with the opt-in dispatcher
            route("POST", "/api/runs", self._runs_control),
            # the owner's open actions and held drafts
            route("GET", "/api/owner", owner_api.listing),
            route("GET", owner, owner_api.show),
            route(
                "POST",
                rf"/api/owner/(?P<handle>{GRANT})/send",
                owner_api.send,
                body_limit=owner_api.MAX_DRAFT_REQUEST,
            ),
            route(
                "POST",
                "/api/owner/send-all",
                owner_api.send_all,
                body_limit=owner_api.MAX_DRAFT_REQUEST * 10,
            ),
            route("POST", rf"/api/owner/(?P<handle>{GRANT})/discard", owner_api.discard),
            route(
                "POST", rf"/api/owner/(?P<handle>{ACTION})/(?P<response>answer)", self._owner_answer
            ),
            route(
                "POST",
                rf"/api/owner/(?P<handle>{ACTION})/(?P<response>seen|done|decline)",
                owner_api.respond,
            ),
            route(
                "POST",
                rf"/api/owner/(?P<report>{requests_api.REPORT})/(?P<response>submitted|dismissed)",
                requests_api.close,
            ),
            # grants: listing, exact content, confirm, decline, revoke
            route("GET", "/api/grants", grants_api.listing),
            route("POST", "/api/grants", grants_api.write),
            route("GET", rf"/api/grants/(?P<handle>{GRANT})", grants_api.show),
            route(
                "POST",
                rf"/api/grants/(?P<handle>{GRANT})/(?P<action>confirm|decline|revoke|edit)",
                grants_api.act,
            ),
            # larger card limits
            route(
                "POST",
                rf"/api/complex/(?P<card>{CARD})/(?P<action>approve|decline|revoke)",
                complex_api.decide,
            ),
            # the owner's own calendar actions
            route("POST", "/api/local-events", report_api.add_local_event),
            route(
                "POST",
                rf"/api/local-events/(?P<event>{LOCAL_EVENT})/remove",
                report_api.remove_local_event,
            ),
            # the permission tidy
            route(
                "POST",
                rf"/api/permission-tidy/(?P<action>{ACTION})/(?P<choice>remove|keep)",
                actions_api.decide_permission_tidy,
            ),
            # voice input never touches the store; `transcribe` takes a WAV body, not JSON
            route("GET", "/api/dictation", self._dictation_status),
            route("POST", "/api/dictation/download", self._dictation_download),
            route(
                "POST",
                dictation_api.TRANSCRIBE_PATH,
                self._dictation_transcribe,
                body_limit=None,
                body_types=dictation_api.WAV_TYPES,
            ),
            # read aloud never touches the store either: the page sends the text it shows
            route("GET", "/api/read-aloud", self._read_aloud.status),
            route("POST", "/api/read-aloud/download", self._read_aloud.download),
            route("POST", read_aloud_api.SPEAK_PATH, self._read_aloud.speak),
        ]

    def _api(
        self,
        environ: Mapping[str, Any],
        start_response: StartResponse,
        method: str,
        found: tuple[Route, re.Match[str]] | None,
    ) -> Iterable[bytes]:
        """What every API row shares: the body limit, the request, the reply, the error reply."""
        try:
            if found is None:
                # Nothing answers here. A POST body is still bounded before it is refused.
                if method != "POST":
                    raise ChamberlainError(ErrorCode.REQUEST_UNKNOWN_HANDLE, "No such endpoint.")
                self._body(environ)
                return self._reply(
                    environ, start_response, 404, _error("not_found", "No such endpoint.")
                )
            row, match = found
            body = b""
            if method == "POST" and row.body_limit is not None:
                body = self._body(environ, row.body_limit)
            request = Request(
                match=match,
                query=parse_qs(str(environ.get("QUERY_STRING", ""))),
                environ=environ,
                body=body,
                zone=self._zone,
                policy=self._policy,
                context=self._context,
                device=self._device(environ),
            )
            path = str(environ.get("PATH_INFO", ""))
            if request.device is not None and method == "POST" and path not in _NOT_AUDITED:
                request.ctx.services.audit.append(
                    actor="human:viewer",
                    kind="viewer.device_request",
                    subject=None,
                    summary=f"From the device {request.device}: POST {path}.",
                )
            data = row.handler(request)
        except ChamberlainError as error:
            return self._reply(
                environ, start_response, _status(error), _error(error.code.value, error.message)
            )
        return self._reply(environ, start_response, 200, data)

    @staticmethod
    def _body(environ: Mapping[str, Any], maximum: int = MAX_BODY) -> bytes:
        length = int(environ.get("CONTENT_LENGTH") or 0)
        if length > maximum:
            raise ChamberlainError(ErrorCode.REQUEST_TOO_LARGE, "Request too large.")
        return environ["wsgi.input"].read(length) if length else b""

    # --- handlers that need the viewer's own state ------------------------------------

    def _report(self, request: Request) -> dict[str, Any]:
        data = report_api.front(request.ctx, request.arg("run"), request.zone)
        data["restart_needed"] = self.restart_note()
        data["restart_expected"] = self.restart_expected()
        data["sign_in"] = signin_api.listing(request.ctx)
        self._passes.settle(request.ctx)
        data["pass_problem"] = self._passes.outcome(request.ctx)
        return data

    def _chat_read(self, request: Request) -> dict[str, Any]:
        return self._chat.read(request.ctx, request.arg("day"), request.arg("after"))

    def _chat_post(self, request: Request) -> dict[str, Any]:
        return self._chat.post(request.ctx, request.json)

    def _runs_control(self, request: Request) -> dict[str, Any]:
        return schedule_api.control(request.ctx, request.json, self._passes)

    def _switch_agent(self, request: Request) -> dict[str, Any]:
        reply = preferences_api.switch_agent(request)
        self.agent_switched = self.agent_switched or reply["changed"]
        return reply

    def _presence(self, request: Request) -> dict[str, Any]:
        ctx = request.ctx
        closed = request.json.get("closed") is True
        # The record says whether the PC's window is open, so a phone's page leaves it alone.
        response: dict[str, Any] = (
            presence.heartbeat(ctx.data_root, now=self._now, closed=closed)
            if request.device is None
            else {"grant": None}
        )
        if not closed and (
            pending := pending_owner_passes(ctx, standalone_asks=count_standalone_for_pass)
        ):
            response["owner_passes"] = pending
        if not closed and self.restart_expected():
            response["restart_expected"] = True
        return response

    def _owner_answer(self, request: Request) -> dict[str, Any]:
        """The owner's typed answer, then a pointer to it in today's chat."""
        response = owner_api.respond(request)
        if isinstance(action := response.get("action"), str):
            response["chat"] = self._chat.send_owner_answer(request.ctx, action)
        return response

    def _dictation_status(self, request: Request) -> dict[str, Any]:
        return self._dictation.status()

    def _dictation_download(self, request: Request) -> dict[str, Any]:
        return self._dictation.download()

    def _dictation_transcribe(self, request: Request) -> dict[str, Any]:
        length = dictation_api.body_length(request.environ)
        return self._dictation.transcribe(request.environ["wsgi.input"].read(length))

    # --- WSGI -------------------------------------------------------------------------

    def __call__(
        self, environ: Mapping[str, Any], start_response: StartResponse
    ) -> Iterable[bytes]:
        path = str(environ.get("PATH_INFO", "/"))
        method = str(environ.get("REQUEST_METHOD", ""))
        start_response = _with_code(start_response)
        found = find(self._table, method, path)
        refusal = check_basics(environ, self._hosts)
        if refusal is None and path.startswith("/api/"):
            refusal = self._check_api(environ, found)
        if refusal is not None:
            if path.startswith("/api/"):
                self._audit_refusal(environ, path, refusal)
            return self._reply(
                environ, start_response, refusal.status, _error("forbidden", "Refused.")
            )
        if path in STATIC_FILES:
            return self._static(environ, start_response, path)
        if path.startswith("/api/"):
            return self._api(environ, start_response, method, found)
        return self._reply(environ, start_response, 404, _error("not_found", "No such page."))

    # --- pieces -----------------------------------------------------------------------

    def _on_tailnet(self, environ: Mapping[str, Any]) -> bool:
        return (
            self._tailnet is not None and (header(environ, "Host") or "").lower() == self._tailnet
        )

    def _device(self, environ: Mapping[str, Any]) -> str | None:
        """The paired device the request is from: only the tailnet name takes a device key."""
        if not self._on_tailnet(environ):
            return None
        return self._devices.name_of(header(environ, TOKEN_HEADER) or "")

    def _check_api(
        self, environ: Mapping[str, Any], found: tuple[Route, re.Match[str]] | None
    ) -> Refusal | None:
        """The data routes' checks for the side the Host header names (see the module doc)."""
        types, needs_key = (
            (JSON_TYPES, True) if found is None else (found[0].body_types, found[0].needs_key)
        )
        if self._on_tailnet(environ):
            origin = f"https://{self._tailnet}"

            def accepts(key: str) -> bool:
                return self._devices.name_of(key) is not None

        elif needs_key:
            origin = self._origin

            def accepts(key: str) -> bool:
                return hmac.compare_digest(key.encode(), self._token.encode())

        else:
            return Refusal(403, "pairing is only over the tailnet name")
        return check_api(environ, accepts if needs_key else None, origin, types)

    def _audit_refusal(self, environ: Mapping[str, Any], path: str, refusal: Refusal) -> None:
        """One audit row per refused API request. The token is never recorded (G-18)."""
        shown = path if _SAFE_PATH.match(path) else "(path)"
        method = str(environ.get("REQUEST_METHOD", ""))[:8]
        summary = f"{refusal.status} {method} {shown}: {refusal.why}."
        if threading.get_ident() != self._home:
            # The store belongs to the serving thread; a transcription runs elsewhere, so the
            # row waits for `write_refusals`, which the server calls from the serving thread.
            self._refused.put((summary, sha256_text(path)))
            return
        self._write_refusal(summary, sha256_text(path))

    def busy(self) -> bool:
        """True while anything runs in this process outside a request: the one answer the
        restart waits on (a chat or pass delivery, a transcription or a model download, a
        refusal not yet audited)."""
        return self.activity.active() or not self._refused.empty()

    def settle(self) -> None:
        """Close the claims of finished manual passes. Call it from the serving thread."""
        with contextlib.suppress(ChamberlainError):
            self._passes.settle(self._context())

    def restart_note(self) -> str | None:
        """What the owner is told about old code: the restarter's note, or for a viewer that
        cannot restart itself, to close it and start it again."""
        if self._restart is not None:
            return self._restart.note()
        return codeprint.viewer_restart_note()

    def restart_expected(self) -> bool:
        """A hand-over is coming, so the page reads a refused connection as reconnecting. Not
        after a failed update: the old viewer keeps serving and an outage is a real one."""
        return self._restart is not None and self._restart.state == "waiting"

    def write_refusals(self) -> None:
        """Audit the refusals made off the serving thread. Call it from the serving thread."""
        while not self._refused.empty():
            summary, digest = self._refused.get_nowait()
            self._write_refusal(summary, digest)

    def _write_refusal(self, summary: str, digest: str) -> None:
        try:
            self._context().services.audit.append(
                actor=REJECT_ACTOR,
                kind="confirm.rejected",
                subject=None,
                summary=summary,
                payload_sha256=digest,
            )
        except Exception:  # an audit failure must not turn a refusal into an error page
            return

    def _static(
        self, environ: Mapping[str, Any], start_response: StartResponse, path: str
    ) -> Iterable[bytes]:
        if environ.get("REQUEST_METHOD") != "GET":
            return self._reply(environ, start_response, 405, _error("method", "Use GET."))
        name, content_type = STATIC_FILES[path]
        body = (STATIC_DIR / name).read_bytes()
        # The page's own files hold nothing of the owner's, so a browser may keep them. It asks
        # every time whether its copy is current, so it never runs old code.
        tag = f'W/"{hashlib.sha256(body).hexdigest()[:32]}"'
        same = tag in (header(environ, "If-None-Match") or "")
        sent = _send(
            environ,
            start_response,
            "304 Not Modified" if same else "200 OK",
            [
                ("Content-Type", content_type),
                ("ETag", tag),
                ("Cache-Control", "no-cache"),
                *(row for row in SECURITY_HEADERS if row[0] != "Cache-Control"),
            ],
            body,
        )
        return [] if same else sent

    @staticmethod
    def _reply(
        environ: Mapping[str, Any],
        start_response: StartResponse,
        status: int,
        data: dict[str, Any],
    ) -> list[bytes]:
        return _send(
            environ,
            start_response,
            f"{status} {_REASONS.get(status, 'Error')}",
            [("Content-Type", "application/json"), *SECURITY_HEADERS],
            json.dumps(data).encode("utf-8"),
        )


def _send(
    environ: Mapping[str, Any],
    start_response: StartResponse,
    status: str,
    headers: list[tuple[str, str]],
    body: bytes,
) -> list[bytes]:
    """One reply, compressed when it is worth it: a phone away from home is on a slow relay."""
    if len(body) > 1000 and "gzip" in (header(environ, "Accept-Encoding") or ""):
        body = gzip.compress(body)
        headers = [*headers, ("Content-Encoding", "gzip")]
    vary = ("Vary", "Accept-Encoding")
    start_response(status, [*headers, vary, ("Content-Length", str(len(body)))])
    return [body]


def _with_code(start_response: StartResponse) -> StartResponse:
    """Say on every response which code this viewer runs (`codeprint.started_id`)."""
    code = codeprint.started_id()

    def wrapped(status: str, headers: list[tuple[str, str]], *rest: Any) -> object:
        extra = [] if code is None else [(codeprint.CODE_HEADER, code)]
        return start_response(status, [*headers, *extra], *rest)

    return wrapped


def _error(code: str, message: str) -> dict[str, Any]:
    return {"error": code, "message": message}


def _status(error: ChamberlainError) -> int:
    if error.code is ErrorCode.REQUEST_UNKNOWN_HANDLE:
        return 404
    if error.code is ErrorCode.REQUEST_TOO_LARGE:
        return 413
    if error.category in (ErrorCategory.CONFLICT, ErrorCategory.NOT_AUTHORISED):
        return 409
    return 400
