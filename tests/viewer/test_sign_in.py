"""Signing a Google source in again from the front page (surface/viewer/signin_api.py)."""

import json
from collections.abc import Callable
from pathlib import Path

from viewer_rig import CALENDAR, Rig

from chamberlain.connectors.calendar_support.secrets import FileStore, SecretStore
from chamberlain.connectors.google_calendar import auth
from chamberlain.surface.viewer.signin_api import SignIns

ACCOUNT = "owner@example.com"
URL = "https://accounts.google.com/o/oauth2/v2/auth?client_id=test-client"
REFRESH = "refresh-token-never-shown"
SECRET = "client-secret-never-shown"


def test_sign_in_again_starts_the_google_flow_and_shows_the_source_healthy(
    rig: Rig, tmp_path: Path
) -> None:
    store = FileStore(tmp_path / "secrets")
    auth.save_client(store, "test-client.apps.googleusercontent.com", SECRET)
    started: list[str] = []

    def authorize(secrets: SecretStore, email: str, on_url: Callable[[str], None]) -> None:
        started.append(email)
        on_url(URL)
        auth.save_refresh_token(secrets, email, REFRESH, auth.SCOPE)

    rig.serve(
        policy=rig.policy,
        sign_ins=SignIns(authorize=authorize, secrets=lambda _: store, spawn=lambda job: job()),
    )
    now = "2026-01-05T09:00:00Z"
    binding = {"kind": "google", "account": ACCOUNT, "calendar_id": "primary"}
    rig.ctx.db.execute(
        "INSERT INTO sources (id, kind, connector, label, binding_json, created_at, updated_at) "
        "VALUES (?, 'calendar', 'google_calendar', 'Work calendar', ?, ?, ?)",
        (CALENDAR, json.dumps(binding), now, now),
    )
    rig.ctx.db.execute(
        "INSERT INTO source_health (source_id, state, checked_at, fix) "
        "VALUES (?, 'sign_in_needed', ?, ?)",
        (CALENDAR, now, auth.relink_fix(ACCOUNT)),
    )

    front = rig.call("GET", "/api/report").body
    assert [(e["source"], e["account"], e["can_sign_in"]) for e in front["sign_in"]] == [
        (CALENDAR, ACCOUNT, True)
    ]

    reply = rig.call("POST", "/api/sign-in", {"source": CALENDAR})
    assert reply.status == 200, reply.body
    assert started == [ACCOUNT]
    assert reply.body["url"] == URL
    shown = rig.last_bytes.decode()
    assert REFRESH not in shown
    assert SECRET not in shown

    # The finished sign-in checked the calendar again; the next look stores it and clears it.
    assert rig.call("GET", "/api/report").body["sign_in"] == []
    assert [tuple(r) for r in rig.rows("SELECT state, fix FROM source_health")] == [("ok", None)]
