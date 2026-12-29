"""The CLI and MCP faces run on the configured app."""

import json
from pathlib import Path

import pytest
from conn_support import full_profile, run_cli, write_profile

from chamberlain.dataroot import DATA_ENV
from chamberlain.surface import cli, runner


def test_s16_s17_config_validate_lists_the_sources_without_and_3_related_checks(
    data_root: Path,
) -> None:
    # s16_config_validate_lists_the_sources_without_touching_secrets
    write_profile(data_root, full_profile())
    code, shown = run_cli("--data", str(data_root), "config", "validate")
    assert code == cli.EXIT_OK
    assert shown["ok"] is True
    assert shown["sources"]["calendar:icloud"] == {"kind": "caldav", "enabled": True}
    assert "calendar:primary" in shown["connectors"]

    # s17_config_show_prints_the_profile_and_no_secret
    write_profile(data_root, full_profile())
    code, shown = run_cli("--data", str(data_root), "config", "show")
    assert code == cli.EXIT_OK
    assert shown["sources"]["mail:work"]["mailbox"] == "me@example.test"
    assert "password" not in json.dumps(shown).replace("password:me@icloud.example", "")

    # s16_config_validate_reports_a_bad_profile_as_an_error_reply
    write_profile(data_root, {"version": 1, "timezone": "Nowhere/None"})
    code, reply = run_cli("--data", str(data_root), "config", "validate")
    assert code == cli.EXIT_FAILED
    assert reply["error"]["code"] == "config.invalid"
    assert reply["error"]["field"] == "timezone"

    # s16_a_tool_call_reports_a_bad_profile_instead_of_crashing
    write_profile(data_root, {"version": 7})
    code, reply = run_cli("--data", str(data_root), "doctor")
    assert code == cli.EXIT_FAILED
    assert reply["error"]["code"] == "config.invalid"


def test_s16_the_tick_reports_a_bad_profile_instead_of_crashing(data_root: Path) -> None:
    write_profile(data_root, {"version": 7})
    code, reply = run_cli("--data", str(data_root), "tick")
    assert code == cli.EXIT_FAILED
    assert reply["error"]["code"] == "config.invalid"


def test_s16_config_commands_need_a_data_root(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(DATA_ENV, raising=False)
    code, reply = run_cli("config", "show")
    assert code == cli.EXIT_FAILED
    assert reply["error"]["code"] == "config.invalid"


def test_t15_the_mcp_server_answers_a_bad_profile_with_an_error_reply(data_root: Path) -> None:
    write_profile(data_root, {"version": 7})
    reply = runner.configured_caller(data_root)("doctor", {})
    assert not reply.ok
    assert reply.error is not None
    assert reply.error.code.value == "config.invalid"
