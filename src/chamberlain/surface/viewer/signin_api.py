"""Signing a source in again from the front page.

Contract: docs/contracts/05-grants.md (G-17: every route is behind the viewer's token and Origin
checks) and 09-storage.md (S-17: tokens live only in the credential store). Routes:

- `POST /api/sign-in` `{"source": id}`: for a Google source that needs sign-in, start the
  loopback sign-in for its account in the background and answer with Google's sign-in address,
  which the page opens in a new tab. One sign-in runs per account; asking again while it waits
  answers with the same address. It gives up after ten minutes.

The front page lists every source that needs sign-in (`SignIns.listing`) with its fix; a source
without a browser sign-in (CalDAV's app-specific password) shows the command to run instead. When
a sign-in finishes, the account's sources are checked again off the serving thread and the
answers are stored on it, at the next listing, so the page shows them healthy. Nothing here ever
reads, returns or logs a token: the sign-in saves it straight to the credential store.
"""

import logging
import re
import threading
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

from chamberlain.app.context import Context, SourceRouter
from chamberlain.attention import repo as attention_repo
from chamberlain.attention.collect import record_health
from chamberlain.connectors.calendar_support.secrets import SecretStore, default_store
from chamberlain.connectors.google_calendar import auth
from chamberlain.domain.capabilities import SourceHealth
from chamberlain.schema.errors import ChamberlainError, ErrorCode
from chamberlain.schema.safelog import log_failure
from chamberlain.surface.viewer.background import Spawn, in_background
from chamberlain.surface.viewer.restart import Activity
from chamberlain.surface.viewer.routes import Request

log = logging.getLogger("chamberlain.viewer")

SIGN_IN_PATH = "/api/sign-in"
URL_WAIT_SECONDS = 15.0
"""How long the button waits for the sign-in to have its address (it binds a local port)."""
TIMED_OUT = "The sign-in timed out after 10 minutes. Press Sign in again to start over."
APPROVE = (
    'Approve access in the new tab (Google shows an "unverified app" screen for your own app: '
    "choose Advanced)."
)

Authorize = Callable[[SecretStore, str, Callable[[str], None]], None]
Secrets = Callable[[Path], SecretStore]
_COMMAND = re.compile(r"`([^`]+)`")


@dataclass
class _Flow:
    """One account's sign-in. Written by its worker, read by the serving thread."""

    sources: tuple[str, ...]
    state: Literal["waiting", "done", "failed"] = "waiting"
    url: str | None = None
    message: str | None = None
    checked: list[tuple[str, SourceHealth | None]] = field(
        default_factory=list[tuple[str, SourceHealth | None]]
    )
    """After a sign-in: each source's fresh health, for the serving thread to store."""
    started: threading.Event = field(default_factory=threading.Event)
    """Set once the address is known or the sign-in has failed."""


class SignIns:
    """The sign-ins this viewer has started, by account."""

    def __init__(
        self,
        *,
        authorize: Authorize | None = None,
        secrets: Secrets | None = None,
        spawn: Spawn | None = None,
        activity: Activity | None = None,
    ) -> None:
        self._authorize = authorize or auth.authorize
        self._secrets = secrets or default_store
        self._spawn = spawn or in_background("chamberlain-sign-in")
        self._activity = activity or Activity()
        self._lock = threading.Lock()
        self._flows: dict[str, _Flow] = {}

    # --- the route ---------------------------------------------------------------------

    def start(self, request: Request) -> dict[str, Any]:
        """`POST /api/sign-in`: Google's sign-in address for the source's account."""
        ctx = request.ctx
        if ctx.rehearsal:
            raise ChamberlainError(
                ErrorCode.CAPABILITY_UNSUPPORTED, "Sign-in is unavailable in a rehearsal."
            )
        source = request.json.get("source")
        self._store_checks(ctx)  # a sign-in that just finished is not started again
        needed = attention_repo.sign_in_needed(ctx.db)
        item = next((n for n in needed if n.source == source), None)
        if item is None or item.kind != "google" or not item.account:
            raise ChamberlainError(
                ErrorCode.REQUEST_INVALID,
                "That source does not need a Google sign-in.",
                field="source",
            )
        account = item.account
        with self._lock:
            flow = self._flows.get(account)
            if flow is None or flow.state != "waiting":
                sources = tuple(
                    n.source for n in needed if n.kind == "google" and n.account == account
                )
                flow = self._begin(ctx, account, sources)
        flow.started.wait(URL_WAIT_SECONDS)
        if flow.url is None:
            raise ChamberlainError(
                ErrorCode.SOURCE_UNAVAILABLE, flow.message or "Google sign-in did not start."
            )
        return {"account": account, "url": flow.url, "note": APPROVE}

    def _begin(self, ctx: Context, account: str, sources: tuple[str, ...]) -> _Flow:
        store = self._secrets(ctx.data_root)
        auth.load_client(store)  # no client saved: say so now, not from the worker
        flow = _Flow(sources)
        self._flows[account] = flow
        router = ctx.sources

        def shown(url: str) -> None:
            flow.url = url
            flow.started.set()

        def work() -> None:
            try:
                self._authorize(store, account, shown)
                flow.checked = [(s, _check(router, s)) for s in sources]
                flow.state = "done"
            except auth.AuthorisationFailed as error:
                flow.state = "failed"
                reason = str(error)
                flow.message = (
                    TIMED_OUT
                    if reason == "timed out"
                    else f"Google did not complete the sign-in ({reason})."
                )
            except ChamberlainError as error:
                flow.state, flow.message = "failed", error.message
            except Exception:
                log_failure(log, "the sign-in for a Google account failed")
                flow.state, flow.message = "failed", "The sign-in stopped unexpectedly."
            finally:
                flow.started.set()

        self._spawn(self._activity.wrap(work))
        return flow

    # --- what the front page shows -----------------------------------------------------

    def listing(self, ctx: Context) -> list[dict[str, Any]]:
        """The sources that need sign-in, one entry per Google account, with how to sign in.
        Call it on the serving thread: it first stores what finished sign-ins found."""
        self._store_checks(ctx)
        entries: dict[tuple[str, str], dict[str, Any]] = {}
        for item in attention_repo.sign_in_needed(ctx.db):
            google = item.kind == "google" and bool(item.account)
            key = ("google", item.account) if google else (item.kind, item.source)
            entry = entries.get(key)
            if entry is not None:
                entry["sources"].append(item.label)
                continue
            found = _COMMAND.search(item.fix or "")
            entry = {
                "source": item.source,
                "sources": [item.label],
                "kind": item.kind,
                "account": item.account,
                "fix": item.fix,
                "command": found.group(1) if found else None,
                "can_sign_in": google and not ctx.rehearsal,
            }
            flow = self._flows.get(item.account) if google else None
            if flow is not None and flow.state != "done":
                entry["state"] = flow.state
                entry["url"] = flow.url if flow.state == "waiting" else None
                entry["message"] = APPROVE if flow.state == "waiting" else flow.message
            entries[key] = entry
        return list(entries.values())

    def _store_checks(self, ctx: Context) -> None:
        with self._lock:
            done = [a for a, f in self._flows.items() if f.state == "done"]
            finished = [self._flows.pop(a) for a in done]
        for flow in finished:
            for source, health in flow.checked:
                record_health(ctx, source, health)


def _check(router: SourceRouter, source: str) -> SourceHealth | None:
    """The source's health, asked again now that the account is signed in."""
    try:
        return router.port(source).health(source)
    except Exception:
        log_failure(log, "health check failed for %s", source)
        return None
