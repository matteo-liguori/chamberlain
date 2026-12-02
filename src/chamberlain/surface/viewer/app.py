"""The viewer's WSGI application: one gate in front of the shell, the views and the confirmations.

Contract: docs/contracts/05-grants.md (G-14, G-17 to G-19). Routes:

- `GET /`, `/icon.svg`, `/manifest.json` and `GET /static/*.js|*.css`: the shell. They hold no
  records, so they need no token, but they still need a loopback peer and the viewer's own
  Host (a rebinding page gets 403).
- `/api/grants...`: handed to the writes track's `ConfirmationApp` for listing,
  exact content, confirmation, decline, revocation and review.
- `/api/complex...`: the owner's answers on larger card limits (`complex_api.py`).
- `/api/owner...`: the owner's open actions and held drafts (`owner_api.py`).
- `/api/report`, `/api/local-events...`, `/api/appointments/...`: the report front page and the
  owner's own calendar actions (`report_api.py`).
- `GET /api/chat`, `POST /api/chat`: read and send in the day's scheduled Codex chat.
- `GET /api/dictation`, `POST /api/dictation/download`, `POST /api/dictation/transcribe`: voice
  input on this computer (`dictation_api.py`). The transcribe body is `audio/wav`, not JSON.
- `GET /api/runs`, `POST /api/runs`: show schedules and operate the opt-in dispatcher.
- `POST /api/presence`: the page's 15-second heartbeat (`presence.py`). The reply may carry a
  `grant` handle the page should open and recent passes with pending owner requests.
- every other `/api/...` route is a read-only view, plus the person's notes.

Every API request carries the token in `X-Chamberlain-Token`; a POST also needs the viewer's own
Origin and a JSON body. A failure is a 403 (or 405 or 415) and, for the API, an audit row.
"""

import contextlib
import json
import queue
import re
import threading
from collections.abc import Callable, Iterable, Mapping
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs

from chamberlain import codeprint
from chamberlain.agents import agent_name
from chamberlain.app.context import Context
from chamberlain.dataroot import checkout_root
from chamberlain.domain.canonical import sha256_text
from chamberlain.livetest.viewer import recent_runs
from chamberlain.runs.notes import add_note, withdraw_note
from chamberlain.runs.notifications import pending_owner_passes
from chamberlain.schema.errors import ChamberlainError, ErrorCategory, ErrorCode
from chamberlain.surface.agent.claude import CLAUDE_MODEL
from chamberlain.surface.agent.codex import CODEX_MODEL, CodexAdapter, open_link
from chamberlain.surface.agent.days import DayChats
from chamberlain.surface.viewer import (
    chat_api,
    complex_api,
    dictation_api,
    owner_api,
    pages,
    presence,
    report_api,
    schedule_api,
    views,
)
from chamberlain.surface.viewer.gate import SECURITY_HEADERS, Refusal, check_api, check_basics
from chamberlain.surface.viewer.restart import Activity, SelfRestart
from chamberlain.writes import permission_tidy
from chamberlain.writes.confirm import MAX_BODY, ConfirmationApp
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
    "/static/page.css": ("page.css", "text/css; charset=utf-8"),
    "/static/vendor/temml.min.js": ("vendor/temml.min.js", "text/javascript; charset=utf-8"),
    "/static/markdown.js": ("markdown.js", "text/javascript; charset=utf-8"),
    "/static/calendar.js": ("calendar.js", "text/javascript; charset=utf-8"),
    "/static/calendar.css": ("calendar.css", "text/css; charset=utf-8"),
    "/static/complex.js": ("complex.js", "text/javascript; charset=utf-8"),
    "/static/livetest.js": ("livetest.js", "text/javascript; charset=utf-8"),
    "/static/report.js": ("report.js", "text/javascript; charset=utf-8"),
    "/static/owner.js": ("owner.js", "text/javascript; charset=utf-8"),
    "/static/owner.css": ("owner.css", "text/css; charset=utf-8"),
    "/static/appointments.js": ("appointments.js", "text/javascript; charset=utf-8"),
    "/static/report.css": ("report.css", "text/css; charset=utf-8"),
    "/static/theme.js": ("theme.js", "text/javascript; charset=utf-8"),
    "/icon.svg": ("icon.svg", "image/svg+xml"),
    "/manifest.json": ("manifest.json", "application/manifest+json"),
}
_SAFE_PATH = re.compile(r"^/api/[A-Za-z0-9_/.-]{0,70}$")
_RUN_REPORT = re.compile(r"^/api/runs/(run_[a-z0-9]{8,32})/reports$")
_PERMISSION_TIDY = re.compile(r"^/api/permission-tidy/(act_[a-z0-9]{8,32})/(remove|keep)$")
_NOTE_WITHDRAW = re.compile(r"^/api/notes/(\d{1,9})/withdraw$")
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
        restart: SelfRestart | None = None,
        activity: Activity | None = None,
    ) -> None:
        self._context = context
        self._now = now
        self._token = token
        self._origin = origin
        self._host = origin.split("://", 1)[-1]
        self._zone = "UTC" if policy is None else policy.zone
        self.activity = activity or Activity()
        self._chat = chat or chat_api.ChatAPI(
            DayChats(checkout_root(), CodexAdapter(), opener=open_link), activity=self.activity
        )
        self._passes = passes or schedule_api.ManualPasses(self._chat.days, activity=self.activity)
        self._dictation = dictation or dictation_api.DictationAPI(None)
        self._home = threading.get_ident()
        self._refused: queue.SimpleQueue[tuple[str, str]] = queue.SimpleQueue()
        self._policy = policy
        self._restart = restart
        self._confirm = ConfirmationApp(context, token=token, origin=origin, policy=policy)

    # --- WSGI -------------------------------------------------------------------------

    def __call__(
        self, environ: Mapping[str, Any], start_response: StartResponse
    ) -> Iterable[bytes]:
        path = str(environ.get("PATH_INFO", "/"))
        start_response = _with_code(start_response)
        refusal = check_basics(environ, self._host)
        if refusal is None and path.startswith("/api/"):
            if path == dictation_api.TRANSCRIBE_PATH:
                refusal = check_api(environ, self._token, self._origin, dictation_api.WAV_TYPES)
            else:
                refusal = check_api(environ, self._token, self._origin)
        if refusal is not None:
            if path.startswith("/api/"):
                self._audit_refusal(environ, path, refusal)
            return self._reply(start_response, refusal.status, _error("forbidden", "Refused."))
        if path in STATIC_FILES:
            return self._static(environ, start_response, path)
        if path.startswith("/api/dictation"):
            return self._voice(environ, start_response, path)
        if path == "/api/grants" or path.startswith("/api/grants/"):
            try:
                return self._confirm(environ, _with_headers(start_response))
            except ChamberlainError as error:
                return self._reply(
                    start_response, _status(error), _error(error.code.value, error.message)
                )
        if path.startswith("/api/"):
            return self._api(environ, start_response, path)
        return self._reply(start_response, 404, _error("not_found", "No such page."))

    # --- pieces -----------------------------------------------------------------------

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
            return self._reply(start_response, 405, _error("method", "Use GET."))
        name, content_type = STATIC_FILES[path]
        body = (STATIC_DIR / name).read_bytes()
        start_response(
            "200 OK",
            [("Content-Type", content_type), ("Content-Length", str(len(body))), *SECURITY_HEADERS],
        )
        return [body]

    def _voice(
        self, environ: Mapping[str, Any], start_response: StartResponse, path: str
    ) -> Iterable[bytes]:
        """Voice input. Never touches the store, so `transcribe` can run off the server thread."""
        method = str(environ.get("REQUEST_METHOD"))
        try:
            if path == "/api/dictation" and method == "GET":
                return self._reply(start_response, 200, self._dictation.status())
            if path == "/api/dictation/download" and method == "POST":
                return self._reply(start_response, 200, self._dictation.download())
            if path == dictation_api.TRANSCRIBE_PATH and method == "POST":
                length = dictation_api.body_length(environ)
                wav = environ["wsgi.input"].read(length)
                return self._reply(start_response, 200, self._dictation.transcribe(wav))
            status, data = 404, _error("not_found", "No such endpoint.")
        except ChamberlainError as error:
            status, data = _status(error), _error(error.code.value, error.message)
        return self._reply(start_response, status, data)

    def _api(
        self, environ: Mapping[str, Any], start_response: StartResponse, path: str
    ) -> Iterable[bytes]:
        method = str(environ.get("REQUEST_METHOD"))
        try:
            maximum = owner_api.MAX_DRAFT_REQUEST if owner_api.draft_send_path(path) else MAX_BODY
            body = self._body(environ, maximum) if method == "POST" else b""
            status, data = self._route(self._context(), method, path, environ, body)
        except ChamberlainError as error:
            status, data = _status(error), _error(error.code.value, error.message)
        return self._reply(start_response, status, data)

    @staticmethod
    def _body(environ: Mapping[str, Any], maximum: int = MAX_BODY) -> bytes:
        length = int(environ.get("CONTENT_LENGTH") or 0)
        if length > maximum:
            raise ChamberlainError(ErrorCode.REQUEST_TOO_LARGE, "Request too large.")
        return environ["wsgi.input"].read(length) if length else b""

    def _route(
        self, ctx: Context, method: str, path: str, environ: Mapping[str, Any], body: bytes
    ) -> tuple[int, dict[str, Any]]:
        query = parse_qs(str(environ.get("QUERY_STRING", "")))
        if path == "/api/chat":
            if method == "GET":
                return 200, self._chat.read(ctx, _arg(query, "day"), _arg(query, "after"))
            return 200, self._chat.post(ctx, _json(body))
        if path == "/api/runs" and method == "POST":
            return 200, schedule_api.control(ctx, _json(body), self._passes)
        if method == "GET":
            return 200, self._read(ctx, path, query)
        if path.startswith("/api/complex/"):
            return 200, complex_api.decide(ctx, path)
        if path == "/api/presence":
            closed = _json(body).get("closed") is True
            response = presence.heartbeat(ctx.data_root, now=self._now, closed=closed)
            if not closed and (
                pending := pending_owner_passes(ctx, standalone_asks=count_standalone_for_pass)
            ):
                response["owner_passes"] = pending
            if not closed and self._restart is not None and self._restart.state is not None:
                response["restart_expected"] = True
            return 200, response
        tidy = _PERMISSION_TIDY.match(path)
        if tidy:
            _json(body)
            permission_tidy.decide(ctx, tidy.group(1), remove=tidy.group(2) == "remove")
            return 200, {"resolved": tidy.group(1)}
        if path.startswith("/api/owner/"):
            response = owner_api.post(ctx, path, _json(body), self._policy)
            if response is not None:
                if path.endswith("/answer") and isinstance(action := response.get("action"), str):
                    response["chat"] = self._chat.send_owner_answer(ctx, action)
                return 200, response
        done = report_api.post(ctx, path, _json(body), self._zone)
        if done is not None:
            return 200, done
        if path == "/api/notes":
            request = _json(body)
            text, card = request.get("text"), request.get("card")
            if not isinstance(text, str):
                raise ChamberlainError(ErrorCode.REQUEST_INVALID, "Give the note text.")
            if "card" in request and not isinstance(card, str):
                raise ChamberlainError(ErrorCode.REQUEST_INVALID, "Choose an open card.")
            return 200, {"id": add_note(ctx, text, card=card)}
        match = _NOTE_WITHDRAW.match(path)
        if match:
            withdraw_note(ctx, int(match.group(1)))
            return 200, {"withdrawn": int(match.group(1))}
        return 404, _error("not_found", "No such endpoint.")

    def _read(self, ctx: Context, path: str, query: dict[str, list[str]]) -> dict[str, Any]:
        if path == "/api/runs":
            return views.runs(ctx, self._chat.days, self._passes)
        if path.startswith("/api/owner"):
            owner = owner_api.read(ctx, path)
            if owner is not None:
                return owner
        route = _READS.get(path)
        if route is not None:
            data = route(ctx, self._zone, query)
            if path == "/api/report":
                data["restart_needed"] = self.restart_note()
            return data
        match = _RUN_REPORT.match(path)
        if match:
            return views.run_reports(ctx, match.group(1))
        raise ChamberlainError(ErrorCode.REQUEST_UNKNOWN_HANDLE, "No such endpoint.")

    @staticmethod
    def _reply(start_response: StartResponse, status: int, data: dict[str, Any]) -> list[bytes]:
        payload = json.dumps(data).encode("utf-8")
        start_response(
            f"{status} {_REASONS.get(status, 'Error')}",
            [
                ("Content-Type", "application/json"),
                ("Content-Length", str(len(payload))),
                *SECURITY_HEADERS,
            ],
        )
        return [payload]


def _with_code(start_response: StartResponse) -> StartResponse:
    """Say on every response which code this viewer runs (`codeprint.started_id`)."""
    code = codeprint.started_id()

    def wrapped(status: str, headers: list[tuple[str, str]], *rest: Any) -> object:
        extra = [] if code is None else [(codeprint.CODE_HEADER, code)]
        return start_response(status, [*headers, *extra], *rest)

    return wrapped


def _with_headers(start_response: StartResponse) -> StartResponse:
    """Add the security headers to what the confirmation app answers."""

    def wrapped(status: str, headers: list[tuple[str, str]], *rest: Any) -> object:
        present = {name.lower() for name, _ in headers}
        extra = [(n, v) for n, v in SECURITY_HEADERS if n.lower() not in present]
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


def _count(query: dict[str, list[str]], name: str, default: int) -> int:
    text = (query.get(name) or [str(default)])[0]
    if not text.isdigit() or len(text) > 3:
        raise ChamberlainError(ErrorCode.REQUEST_INVALID, f"{name} is a whole number.", field=name)
    return int(text)


_Query = dict[str, list[str]]


def _arg(query: _Query, name: str, default: str | None = None) -> str | None:
    return (query.get(name) or [default])[0]


def _agent_model(ctx: Context) -> dict[str, str]:
    """The agent that runs the passes and its model: the page names them to the owner."""
    model = CLAUDE_MODEL if ctx.agent == "claude" else CODEX_MODEL
    return {"agent": ctx.agent, "agent_name": agent_name(ctx.agent), "model": model}


_READS: dict[str, Callable[[Context, str, _Query], dict[str, Any]]] = {
    "/api/report": lambda c, z, q: report_api.front(c, _arg(q, "run"), z),
    "/api/startup": lambda c, z, q: {"rehearsal": c.rehearsal, **_agent_model(c)},
    "/api/overview": lambda c, z, q: views.overview(c),
    "/api/work": lambda c, z, q: views.work(c),
    "/api/uncertain": lambda c, z, q: views.uncertain(c),
    "/api/calendar": lambda c, z, q: pages.calendar(c, z, _arg(q, "start"), _arg(q, "until")),
    "/api/permission-tidy": lambda c, z, q: {"permission_tidy": permission_tidy.pending(c)},
    "/api/reports": lambda c, z, q: pages.reports_of_day(c, _arg(q, "day", "") or ""),
    "/api/cards": lambda c, z, q: complex_api.with_complex(c, pages.cards(c, _arg(q, "card"))),
    "/api/complex": lambda c, z, q: complex_api.overview(c),
    "/api/timeline": lambda c, z, q: pages.timeline(c, z, _arg(q, "until"), _count(q, "days", 7)),
    "/api/activity": lambda c, z, q: views.activity(c, z, _arg(q, "day")),
    "/api/live-test": lambda c, z, q: recent_runs(c.data_root),
    "/api/storage": lambda c, z, q: views.storage(c),
    "/api/notes": lambda c, z, q: views.notes(c),
}


def _json(body: bytes) -> dict[str, Any]:
    try:
        data: object = json.loads(body or b"{}")
    except ValueError:
        raise ChamberlainError(ErrorCode.REQUEST_INVALID, "The body is not JSON.") from None
    if not isinstance(data, dict):
        raise ChamberlainError(ErrorCode.REQUEST_INVALID, "The body is not an object.")
    return {str(key): value for key, value in data.items()}  # pyright: ignore[reportUnknownVariableType, reportUnknownArgumentType]
