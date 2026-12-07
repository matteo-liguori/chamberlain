"""The connection profile: shape, validation, secrets never stored, router building."""

import copy
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
import yaml
from conn_support import full_profile, write_profile

from chamberlain.connections import (
    load_connections,
    open_app,
    parse_connections,
    to_document,
)
from chamberlain.connections.build import build_router, build_runtime
from chamberlain.connections.load import dump_connections, profile_path, set_agent
from chamberlain.domain.grants import Requirement
from chamberlain.ports.clock import ManualClock
from chamberlain.schema.errors import ChamberlainError, ErrorCode
from support.memory_secrets import MemorySecrets


def test_s16_s17_a_missing_profile_is_an_empty_one_and_3_related_checks(
    data_root: Path, secrets: MemorySecrets, clock: ManualClock
) -> None:
    # s16_a_missing_profile_is_an_empty_one
    assert load_connections(data_root).sources == {}

    # s16_a_full_profile_builds_every_connector_kind
    write_profile(data_root, full_profile())
    connections = load_connections(data_root)
    runtime = build_runtime(connections, data_root, clock, secrets=secrets)
    assert sorted(runtime.sources.mail) == ["mail:work"]
    assert sorted(runtime.sources.contacts) == ["contacts:work"]
    assert sorted(runtime.sources.calendar) == [
        "calendar:icloud",
        "calendar:primary",
        "calendar:work",
    ]
    assert runtime.policy.send_known is Requirement.HUMAN_CONFIRMATION
    assert runtime.policy.sends_per_hour == 10
    assert runtime.policy.zone == "Europe/London"

    # s16_the_caldav_register_output_is_a_valid_source: `caldav.setup register` writes exactly t
    write_profile(
        data_root,
        {
            "version": 1,
            "sources": {
                "calendar:icloud": {
                    "kind": "caldav",
                    "url": "https://caldav.example.test/u/cal/",
                    "username": "me@icloud.example",
                    "credential": "password:me@icloud.example",
                }
            },
        },
    )
    assert "calendar:icloud" in load_connections(data_root).sources

    # s17_no_field_can_hold_a_secret
    document = full_profile()
    document["sources"]["calendar:icloud"]["password"] = "hunter2-hunter2"
    write_profile(data_root, document)
    with pytest.raises(ChamberlainError) as raised:
        load_connections(data_root)
    assert raised.value.code is ErrorCode.CONFIG_INVALID
    assert raised.value.field is not None
    assert raised.value.field.endswith("password")
    assert "hunter2" not in raised.value.message + raised.value.detail


Mutation = Callable[[dict[str, Any]], object]


def test_s16_a_malformed_profile_is_config_invalid_not_a_traceback(data_root: Path) -> None:
    mutations: list[Mutation] = [
        lambda d: d.update(version=2),
        lambda d: d.update(timezone="Mars/Olympus"),
        lambda d: d["sources"].update({"mail:bad": {"kind": "caldav"}}),
        lambda d: d["sources"]["mail:work"].pop("inbox_folder_id"),
        lambda d: d["sources"]["mail:work"].update(mailbox="not-an-address"),
        lambda d: d["write_policy"].update(sends_per_hour=500),
        lambda d: d["sources"].update({"mail:Upper": d["sources"]["mail:work"]}),
        lambda d: d["sources"].update({"calendar:oops": d["sources"]["mail:work"]}),
    ]
    for index, mutate in enumerate(mutations):
        document = copy.deepcopy(full_profile())
        mutate(document)
        write_profile(data_root, document)
        with pytest.raises(ChamberlainError) as raised:
            load_connections(data_root)
        assert raised.value.code is ErrorCode.CONFIG_INVALID, index


def test_s16_a_yaml_syntax_error_is_config_invalid(data_root: Path) -> None:
    path = profile_path(data_root)
    path.parent.mkdir(parents=True)
    path.write_text("sources: [unclosed\n", encoding="utf-8")
    with pytest.raises(ChamberlainError) as raised:
        load_connections(data_root)
    assert raised.value.code is ErrorCode.CONFIG_INVALID


def test_g12_s16_the_policy_cannot_loosen_a_mandatory_row_and_1_related_checks(
    data_root: Path, secrets: MemorySecrets, clock: ManualClock
) -> None:
    # g12_the_policy_cannot_loosen_a_mandatory_row
    connections = parse_connections({"write_policy": {"other": "none"}})
    with pytest.raises(ChamberlainError) as raised:
        build_runtime(connections, Path("unused"), ManualClock())
    assert raised.value.code is ErrorCode.CONFIG_INVALID

    # s16_disabled_sources_get_no_connector
    document = full_profile()
    document["sources"]["calendar:icloud"]["enabled"] = False
    write_profile(data_root, document)
    router = build_router(load_connections(data_root), data_root, clock, secrets=secrets)
    assert "calendar:icloud" not in router.calendar


def test_s17_s16_an_insecure_caldav_url_is_refused_when_building_and_3_related_checks(
    data_root: Path, secrets: MemorySecrets, clock: ManualClock
) -> None:
    # s17_an_insecure_caldav_url_is_refused_when_building
    document = full_profile()
    document["sources"]["calendar:icloud"]["url"] = "http://caldav.example.test/cal/"
    connections = parse_connections(document)
    with pytest.raises(ChamberlainError):
        build_router(connections, data_root, clock, secrets=secrets)

    # s16_dump_and_load_round_trip
    connections = parse_connections(full_profile())
    write_profile(data_root, full_profile())
    assert load_connections(data_root) == connections
    assert yaml.safe_load(dump_connections(connections))["version"] == 1

    # s17_show_has_no_secret_values
    secrets.set("chamberlain.caldav", "password:me@icloud.example", "app-password-value")
    shown = str(to_document(parse_connections(full_profile())))
    assert "app-password-value" not in shown
    assert "password:me@icloud.example" in shown  # the reference, not the secret

    # s16_open_app_with_no_profile_runs_with_no_sources
    app = open_app(data_root, clock=clock)
    try:
        assert app.call("doctor", {}).ok
    finally:
        app.close()


def test_s16_open_app_fills_the_sources_table_once_and_1_related_checks(
    data_root: Path, secrets: MemorySecrets, clock: ManualClock
) -> None:
    # s16_open_app_fills_the_sources_table_once
    write_profile(data_root, full_profile())
    app = open_app(data_root, clock=clock, secrets=secrets)
    try:
        rows = app.context.db.execute("SELECT id, kind, state FROM sources ORDER BY id").fetchall()
        assert [(r["id"], r["kind"], r["state"]) for r in rows] == [
            ("calendar:icloud", "calendar", "enabled"),
            ("calendar:primary", "calendar", "enabled"),
            ("calendar:work", "calendar", "enabled"),
            ("contacts:work", "contacts", "enabled"),
            ("mail:work", "mail", "enabled"),
        ]
        binding = app.context.db.execute(
            "SELECT binding_json FROM sources WHERE id = 'calendar:icloud'"
        ).fetchone()[0]
        assert "password:me@icloud.example" in binding
    finally:
        app.close()
    clock.advance(minutes=5)
    again = open_app(data_root, clock=clock, secrets=secrets)
    try:
        moved = again.context.db.execute(
            "SELECT count(*) FROM sources WHERE updated_at <> created_at"
        ).fetchone()[0]
        assert moved == 0
    finally:
        again.close()

    # s16_a_source_removed_from_the_profile_is_disabled_not_deleted
    write_profile(data_root, full_profile())
    open_app(data_root, clock=clock, secrets=secrets).close()
    document = full_profile()
    del document["sources"]["calendar:icloud"]
    write_profile(data_root, document)
    app = open_app(data_root, clock=clock, secrets=secrets)
    try:
        state = app.context.db.execute(
            "SELECT state FROM sources WHERE id = 'calendar:icloud'"
        ).fetchone()[0]
        assert state == "disabled"
    finally:
        app.close()


def test_s16_a_malformed_profile_stops_open_app_before_the_and_1_related_checks(
    data_root: Path, clock: ManualClock, secrets: MemorySecrets
) -> None:
    # s16_a_malformed_profile_stops_open_app_before_the_store_is_created
    write_profile(data_root, {"version": 9})
    with pytest.raises(ChamberlainError):
        open_app(data_root, clock=clock)
    assert not (data_root / "chamberlain.sqlite3").exists()

    # s16_an_owl_source_is_unavailable_not_a_crash
    owl = full_profile()["sources"]["calendar:work"]
    write_profile(data_root, {"version": 1, "sources": {"calendar:work": owl}})
    app = open_app(data_root, clock=clock, secrets=secrets)
    try:
        health = app.context.sources.calendar_port("calendar:work").health("calendar:work")
        assert health.state.value == "unavailable"
    finally:
        app.close()


def test_authorised_senders_in_the_profile_reach_the_and_1_related_checks(
    data_root: Path,
) -> None:
    # authorised_senders_in_the_profile_reach_the_store_at_start
    from chamberlain.connections import open_app
    from chamberlain.store.schema import AUTHORISED_SENDERS_KEY, get_state

    write_profile(
        data_root,
        {
            "version": 1,
            "authorised_senders": {
                "owner": ["Me@Example.org"],
                "others": [{"address": "pa@example.org", "scope": ["ask_only"], "note": "PA"}],
            },
        },
    )
    app = open_app(data_root)
    try:
        stored = get_state(app.context.db, AUTHORISED_SENDERS_KEY)
    finally:
        app.close()
    assert stored is not None
    assert "me@example.org" in stored
    assert "pa@example.org" in stored

    # a_bad_authorised_sender_scope_is_config_invalid
    write_profile(
        data_root,
        {
            "version": 1,
            "authorised_senders": {
                "others": [{"address": "a@example.org", "scope": ["everything"]}]
            },
        },
    )
    with pytest.raises(ChamberlainError) as raised:
        load_connections(data_root)
    assert raised.value.code is ErrorCode.CONFIG_INVALID


def test_s16_the_stored_binding_of_every_kind_keeps_its_field_order() -> None:
    sources = {
        "mail:work": {
            "kind": "thunderbird", "label": "Work", "account_id": "a1", "mailbox": "me@x.org",
            "inbox_folder_id": "i", "sent_folder_id": "s", "draft_folder_id": "d",
            "trash_folder_id": "t",
        },
        "contacts:book": {"kind": "thunderbird_contacts", "address_book_ids": ["b1", "b2"]},
        "calendar:owl": {"kind": "owl", "calendar_id": "c1", "commitments": False},
        "calendar:google": {"kind": "google", "account": "me@x.org", "calendar_id": "primary"},
        "calendar:dav": {
            "kind": "caldav", "url": "https://h/u/cal/", "username": "u", "credential": "cr",
            "address": "a@b.c",
        },
    }  # fmt: skip
    stored = {
        key: source.model_dump_json(exclude_none=True)
        for key, source in parse_connections({"version": 1, "sources": sources}).sources.items()
    }
    head = '"enabled":true,"commitments":true,"test_only":false'
    assert stored == {
        "mail:work": '{"label":"Work",' + head + ',"kind":"thunderbird","account_id":"a1",'
        '"mailbox":"me@x.org","inbox_folder_id":"i","sent_folder_id":"s",'
        '"draft_folder_id":"d","trash_folder_id":"t","sent_copy":"client"}',
        "contacts:book": '{"label":"",' + head + ',"kind":"thunderbird_contacts",'
        '"address_book_ids":["b1","b2"]}',
        "calendar:owl": '{"label":"","enabled":true,"commitments":false,"test_only":false,'
        '"kind":"owl",'
        '"calendar_id":"c1"}',
        "calendar:google": '{"label":"",' + head + ',"kind":"google","account":"me@x.org",'
        '"calendar_id":"primary"}',
        "calendar:dav": '{"label":"",' + head + ',"kind":"caldav","url":"https://h/u/cal/",'
        '"username":"u","credential":"cr","address":"a@b.c"}',
    }


def test_a_section_the_core_does_not_know_loads_and_survives_an_edit(data_root: Path) -> None:
    """The dev package keeps `live_test` here; the core must neither refuse nor drop it."""
    path = profile_path(data_root)
    path.parent.mkdir(parents=True)
    path.write_text("version: 1\nlive_test: {enabled: true} # theirs\n", encoding="utf-8")

    assert load_connections(data_root).sources == {}
    assert set_agent(data_root, "claude")

    assert "live_test: {enabled: true} # theirs" in path.read_text(encoding="utf-8")
