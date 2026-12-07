"""Signing a Google source in again from the front page (surface/viewer/signin_api.py)."""

import json
import threading
from collections.abc import Callable

from viewer_rig import CALENDAR, Rig

from chamberlain.connectors.calendar_support.secrets import SecretStore
from chamberlain.connectors.google_calendar import auth
from chamberlain.surface.viewer.signin_api import SignIns
from support.memory_secrets import MemorySecrets

ACCOUNT = "owner@example.com"
URL = "https://accounts.google.com/o/oauth2/v2/auth?client_id=test-client"
REFRESH = "refresh-token-never-shown"
SECRET = "client-secret-never-shown"


def test_the_sign_in_button_answers_with_the_url_while_the_flow_keeps_running(rig: Rig) -> None:
    store = MemorySecrets()
    auth.save_client(store, "test-client.apps.googleusercontent.com", SECRET)
    finish = threading.Event()
    finished = threading.Event()

    def authorize(secrets: SecretStore, email: str, on_url: Callable[[str], None]) -> None:
        on_url(URL)
        finish.wait(10)  # the owner is still approving in the other tab
        auth.save_refresh_token(secrets, email, REFRESH, auth.SCOPE)
        finished.set()

    rig.serve(
        policy=rig.policy,
        sign_ins=SignIns(authorize=authorize, secrets=lambda _: store),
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
    assert reply.body == {"url": URL}
    assert not finished.is_set()  # the reply did not wait for the sign-in to finish
    shown = rig.last_bytes.decode()
    assert REFRESH not in shown
    assert SECRET not in shown
    finish.set()
    assert finished.wait(10)
