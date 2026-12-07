"""Signing a source in again from the front page.

Contract: docs/contracts/05-grants.md (G-17: every route is behind the viewer's token and Origin
checks) and 09-storage.md (S-17: tokens live only in the credential store). Route:

- `POST /api/sign-in` `{"source": id}`: for a Google source that needs sign-in, start the
  loopback sign-in for its account in the background and answer with Google's sign-in address,
  which the page opens in a new tab. The sign-in saves its token straight to the credential
  store; the next ordinary tick checks the source again and clears the card.
"""

import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any

from chamberlain.app.context import Context
from chamberlain.attention import repo as attention_repo
from chamberlain.connectors.calendar_support.secrets import SecretStore, default_store
from chamberlain.connectors.google_calendar import auth
from chamberlain.schema.errors import ChamberlainError, ErrorCode
from chamberlain.surface.viewer.background import in_background
from chamberlain.surface.viewer.restart import Activity
from chamberlain.surface.viewer.routes import Request

SIGN_IN_PATH = "/api/sign-in"
URL_WAIT_SECONDS = 15.0
"""How long the button waits for the sign-in to have its address (it binds a local port)."""

Authorize = Callable[[SecretStore, str, Callable[[str], None]], None]
Secrets = Callable[[Path], SecretStore]


class SignIns:
    def __init__(
        self,
        *,
        authorize: Authorize | None = None,
        secrets: Secrets | None = None,
        activity: Activity | None = None,
    ) -> None:
        self._authorize = authorize or auth.authorize
        self._secrets = secrets or default_store
        self._activity = activity or Activity()
        self._spawn = in_background("chamberlain-sign-in")

    def start(self, request: Request) -> dict[str, Any]:
        """`POST /api/sign-in`: Google's sign-in address for the source's account."""
        ctx = request.ctx
        source = request.json.get("source")
        item = next((n for n in attention_repo.sign_in_needed(ctx.db) if n.source == source), None)
        if item is None or item.kind != "google" or not item.account:
            raise ChamberlainError(
                ErrorCode.REQUEST_INVALID,
                "That source does not need a Google sign-in.",
                field="source",
            )
        store = self._secrets(ctx.data_root)
        auth.load_client(store)  # no client saved: say so now, not from the worker
        urls: list[str] = []
        ready = threading.Event()

        def shown(url: str) -> None:
            urls.append(url)
            ready.set()

        def work() -> None:
            try:
                self._authorize(store, item.account, shown)
            finally:
                ready.set()  # a sign-in that failed before it had an address

        self._spawn(self._activity.wrap(work))
        ready.wait(URL_WAIT_SECONDS)
        if not urls:
            raise ChamberlainError(ErrorCode.SOURCE_UNAVAILABLE, "Google sign-in did not start.")
        return {"url": urls[0]}


def listing(ctx: Context) -> list[dict[str, Any]]:
    """The sources that need sign-in, one entry per Google account (or per other source)."""
    entries: dict[tuple[str, str], dict[str, Any]] = {}
    for item in attention_repo.sign_in_needed(ctx.db):
        google = item.kind == "google" and bool(item.account)
        key = ("google", item.account) if google else (item.kind, item.source)
        entry = entries.get(key)
        if entry is None:
            entry = entries[key] = {
                "source": item.source,
                "sources": [],
                "account": item.account,
                "fix": item.fix,
                "can_sign_in": google,
            }
        entry["sources"].append(item.label)
    return list(entries.values())
