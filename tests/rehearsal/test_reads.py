"""Rehearsal reads over the real bridge code against a synthetic Thunderbird."""

from collections.abc import Mapping
from pathlib import Path

import pytest

from chamberlain.app.wiring import run_tick
from chamberlain.attention import delivery_check
from chamberlain.connections import rehearsal
from chamberlain.connections.app import open_app
from chamberlain.connectors.calendar_support import secrets
from chamberlain.connectors.calendar_support.http import HttpReply, UrllibTransport
from chamberlain.connectors.thunderbird.calendar import ThunderbirdCalendar
from chamberlain.connectors.thunderbird.client import BridgeClient
from chamberlain.connectors.thunderbird.protocol import Command, CopiesArgs
from chamberlain.domain.capabilities import HealthState
from chamberlain.domain.grants import GrantState
from chamberlain.domain.mail import FolderRole
from chamberlain.domain.timefmt import ts
from chamberlain.ports.clock import ManualClock
from chamberlain.schema.base import Model
from chamberlain.schema.errors import ErrorCode
from chamberlain.schema.tools import StartResponse
from chamberlain.store.schema import set_state
from chamberlain.surface.viewer import presence
from chamberlain.writes import repo
from chamberlain.writes.confirm import confirm_grant
from thunderbird.thunderbird_rig import ACCOUNT, CALENDAR_ID, MAILBOX, running

MAIL = "mail:work"
OWL = "calendar:work"


def test_rehearsal_start_and_delivery_check_use_real_reads_without_active_probes(
    data_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    bridge = data_root / "bridge"
    bridge.mkdir(parents=True)
    monkeypatch.setattr(rehearsal, "schedule_expiry", lambda _path, _info: None)
    with running(bridge) as thunderbird:
        config = data_root / "config" / "connections.yaml"
        config.parent.mkdir()
        config.write_bytes(
            f"""version: 1
review: {{enabled: false}}
viewer: {{open_on_start: true}}
sources:
  {MAIL}:
    kind: thunderbird
    account_id: {ACCOUNT}
    mailbox: {MAILBOX}
    inbox_folder_id: {thunderbird.folder_id(FolderRole.INBOX)}
    sent_folder_id: {thunderbird.folder_id(FolderRole.SENT)}
    draft_folder_id: {thunderbird.folder_id(FolderRole.DRAFTS)}
    trash_folder_id: {thunderbird.folder_id(FolderRole.TRASH)}
  {OWL}:
    kind: owl
    calendar_id: {CALENDAR_ID}
""".encode()
        )
        clock = thunderbird.clock
        live = open_app(data_root, clock=clock)
        set_state(live.context.db, clock, "attention.last_tick_at", ts(clock.now()))
        live.close()
        copy = rehearsal.start(data_root, clock=clock)
        assert not (copy / "bridge").exists()
        thunderbird.seed(
            internet_message_id="<cache@example.test>",
            subject="A message in the Thunderbird cache",
            date_ms=int(clock.now().timestamp() - 30) * 1000,
        )

        requests: list[tuple[Command, Model]] = []
        accidental: list[str] = []
        call = BridgeClient.call

        def observe(client: BridgeClient, command: Command, args: Model, **kwargs):
            requests.append((command, args))
            return call(client, command, args, **kwargs)

        monkeypatch.setattr(BridgeClient, "call", observe)
        monkeypatch.setattr(presence, "open_viewer", lambda *_a, **_kw: accidental.append("viewer"))
        monkeypatch.setattr(
            ThunderbirdCalendar, "probe", lambda *_a, **_kw: accidental.append("Owl probe")
        )
        monkeypatch.setattr(delivery_check, "sleep", lambda _: pytest.fail("delivery wait"))

        app = open_app(copy, clock=clock)
        try:
            response = app.call("start", {"agent": "rehearsal-test"})
            assert isinstance(response.data, StartResponse), response
            assert {source.id: source.state for source in response.data.sources} == {
                MAIL: HealthState.STALE,
                OWL: HealthState.STALE,
            }
            db = app.context.db
            assert db.execute("SELECT COUNT(*) FROM mail_seen").fetchone()[0] == 1
            assert db.execute("SELECT COUNT(*) FROM rehearsal_writes").fetchone()[0] == 0
            waiting = repo.grants_in_states(db, (GrantState.PROPOSED,), MAIL)
            assert len(waiting) == 1
            [grant] = waiting
            confirm_grant(app.context, grant.handle, {"content_sha256": grant.content_sha256})
            run_tick(app)
            [write] = db.execute("SELECT kind, source FROM rehearsal_writes")
            assert tuple(write) == ("mail.send", MAIL)
            record = delivery_check.records(db)[MAIL]
            assert record.result == "simulated"
            assert record.pending is None
            health = db.execute(
                "SELECT state, fresh_as_of FROM source_health WHERE source_id = ?", (MAIL,)
            ).fetchone()
            assert tuple(health) == ("stale", None)
        finally:
            app.close()

        commands = {command for command, _ in requests}
        assert Command.QUERY in commands
        assert Command.CALENDAR_QUERY in commands
        assert commands.isdisjoint({Command.REFRESH, Command.COMPOSE, Command.QUIT})
        assert all(not args.refresh for _, args in requests if isinstance(args, CopiesArgs))
        assert accidental == []


def test_rehearsal_calendar_can_read_with_live_fallback_credentials(
    data_root: Path, clock: ManualClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(rehearsal, "schedule_expiry", lambda _path, _info: None)
    monkeypatch.setattr(secrets, "keyring_usable", lambda: False)
    config = data_root / "config" / "connections.yaml"
    config.parent.mkdir(parents=True)
    config.write_bytes(
        b"""version: 1
sources:
  calendar:example:
    kind: caldav
    username: owner@example.test
    url: https://caldav.example.test/calendars/example/
    credential: password:owner@example.test
"""
    )
    credential_file = data_root / "secrets" / "chamberlain.caldav.json"
    credential_file.parent.mkdir()
    credential_file.write_bytes(b'{"password:owner@example.test":"synthetic password"}')
    credentials_before = credential_file.read_bytes(), credential_file.stat().st_mtime_ns

    def respond(_self, method: str, url: str, *, headers: Mapping[str, str], **_kwargs):
        assert method == "PROPFIND"
        assert url == "https://caldav.example.test/calendars/example/"
        assert headers["Authorization"].startswith("Basic ")
        return HttpReply(207)

    monkeypatch.setattr(UrllibTransport, "send", respond)
    live = open_app(data_root, clock=clock)
    live.close()
    copy = rehearsal.start(data_root, clock=clock)
    app = open_app(copy, clock=clock)
    try:
        source = "calendar:example"
        health = app.context.sources.calendar_port(source).health(source)
        assert health.state is HealthState.OK
        assert not (copy / "secrets").exists()
        assert (credential_file.read_bytes(), credential_file.stat().st_mtime_ns) == (
            credentials_before
        )
    finally:
        app.close()


def test_open_app_refuses_further_tools_after_rehearsal_expires(
    data_root: Path, clock: ManualClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(rehearsal, "schedule_expiry", lambda _path, _info: None)
    live = open_app(data_root, clock=clock)
    live.close()
    app = open_app(rehearsal.start(data_root, clock=clock), clock=clock)
    try:
        clock.advance(hours=24)
        response = app.call("start", {})
        assert response.error is not None
        assert response.error.code is ErrorCode.CONFIG_INVALID
        assert "expired" in response.error.message
        assert app.context.db.execute("SELECT COUNT(*) FROM sessions").fetchone()[0] == 0
    finally:
        app.close()
