"""`setup agent`: the Codex block and the Claude project file, with a fake server probe."""

import json
import tomllib
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path

import pytest

from chamberlain.connections import agent_setup
from chamberlain.connections.agent_setup import (
    parse_initialize,
    replace_block,
    setup_claude,
    setup_codex,
)
from chamberlain.schema.errors import ChamberlainError

ROOT = Path("C:/data/chamberlain-data")
PYTHON = Path("C:/dev/chamberlain/.venv/Scripts/python.exe")
NOW = datetime(2026, 1, 5, 17, 0, tzinfo=UTC)
ARGS = 'args = ["-m", "chamberlain.surface.mcp_server", "--data", "C:/data/chamberlain-data"]'


class Probe:
    def __init__(self) -> None:
        self.commands: list[list[str]] = []

    def __call__(self, command: Sequence[str]) -> tuple[str, str]:
        self.commands.append(list(command))
        return "chamberlain", "1.0.0"


def codex(config: Path, *, apply: bool, probe: Probe) -> list[str]:
    return setup_codex(
        ROOT,
        apply=apply,
        config=config,
        project=config.parent.parent / "workspace",
        python=PYTHON,
        probe=probe,
        now=lambda: NOW,
    )


def test_codex_dry_run_shows_the_block_and_writes_nothing(tmp_path: Path) -> None:
    config = tmp_path / ".codex" / "config.toml"
    probe = Probe()
    lines = codex(config, apply=False, probe=probe)
    assert "[mcp_servers.chamberlain]" in "\n".join(lines)
    assert not config.exists()
    assert not (tmp_path / "workspace").exists()
    assert probe.commands == []


def test_codex_apply_replaces_only_its_own_block_after_a_backup(tmp_path: Path) -> None:
    config = tmp_path / ".codex" / "config.toml"
    config.parent.mkdir()
    config.write_text(
        'model = "x"\n\n[mcp_servers.other]\ncommand = "o"\n\n'
        '[mcp_servers.chamberlain]\ncommand = "old"\nargs = []\n\n'
        '[mcp_servers.chamberlain.env]\nA = "1"\n\n[projects.a]\ntrust = "yes"\n',
        encoding="utf-8",
    )
    probe = Probe()
    lines = codex(config, apply=True, probe=probe)
    text = config.read_text(encoding="utf-8")
    assert 'command = "old"' not in text
    assert "[mcp_servers.chamberlain]" not in text
    assert "chamberlain.env" not in text
    for kept in ('model = "x"', "[mcp_servers.other]", '[projects.a]\ntrust = "yes"'):
        assert kept in text
    workspace = (tmp_path / "workspace").resolve()
    assert tomllib.loads(text)["projects"][str(workspace)] == {"trust_level": "trusted"}
    local = workspace / ".codex" / "config.toml"
    contents = local.read_text(encoding="utf-8")
    assert ARGS in contents
    server = tomllib.loads(contents)["mcp_servers"]["chamberlain"]
    assert server["required"] is True
    assert server["startup_readiness"] == "catalog"
    assert server["startup_timeout_sec"] == 60
    assert server["default_tools_approval_mode"] == "approve"
    assert len(list(config.parent.glob("config.toml.bak-*"))) == 1
    assert probe.commands[0][0] == PYTHON.as_posix()
    assert lines[-1] == "Verified: the server answered as chamberlain 1.0.0."
    codex(config, apply=True, probe=probe)  # again: nothing to change, no second backup
    assert config.read_text(encoding="utf-8") == text
    assert local.read_text(encoding="utf-8") == contents
    assert len(list(config.parent.glob("config.toml.bak-*"))) == 1


def test_setup_restores_the_project_if_the_global_write_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    workspace = tmp_path / "workspace"
    local = workspace / ".codex" / "config.toml"
    shared = tmp_path / ".codex" / "config.toml"
    local.parent.mkdir(parents=True)
    shared.parent.mkdir()
    local.write_bytes(b'model = "custom"\r\n')
    shared.write_bytes(b'model = "default"\r\n')
    old = local.read_bytes(), shared.read_bytes()
    write = agent_setup._write_bytes

    def fail_second(path: Path, value: str) -> None:
        if path == shared:
            raise PermissionError("synthetic global write conflict")
        write(path, value)

    monkeypatch.setattr(agent_setup, "_write_bytes", fail_second)
    with pytest.raises(ChamberlainError, match="Could not configure the Codex project"):
        codex(shared, apply=True, probe=Probe())
    assert (local.read_bytes(), shared.read_bytes()) == old


def test_replace_block_appends_when_absent() -> None:
    assert replace_block("a = 1\n", "[x]\n") == "a = 1\n\n[x]\n"
    assert replace_block("", "[x]\n") == "[x]\n"


def test_claude_without_a_project_prints_the_command() -> None:
    lines = setup_claude(ROOT, apply=False, python=PYTHON)
    assert "claude mcp add chamberlain --" in "\n".join(lines)


def test_claude_project_file_is_merged_and_backed_up(tmp_path: Path) -> None:
    project = tmp_path / "proj"
    project.mkdir()
    (project / ".mcp.json").write_text(
        json.dumps({"mcpServers": {"other": {"command": "o"}}}), encoding="utf-8"
    )
    probe = Probe()
    setup_claude(ROOT, apply=False, project=project, python=PYTHON, probe=probe)
    assert "chamberlain" not in (project / ".mcp.json").read_text(encoding="utf-8")
    lines = setup_claude(
        ROOT, apply=True, project=project, python=PYTHON, probe=probe, now=lambda: NOW
    )
    servers = json.loads((project / ".mcp.json").read_text(encoding="utf-8"))["mcpServers"]
    assert servers["other"] == {"command": "o"}
    assert servers["chamberlain"]["args"][-2:] == ["--data", "C:/data/chamberlain-data"]
    assert len(list(project.glob(".mcp.json.bak-*"))) == 1
    assert lines[-1].startswith("Verified")


def test_parse_initialize_reads_name_and_version_or_fails() -> None:
    ok = json.dumps({"result": {"serverInfo": {"name": "chamberlain", "version": "1.2.3"}}})
    assert parse_initialize(ok) == ("chamberlain", "1.2.3")
    with pytest.raises(ChamberlainError):
        parse_initialize("")


def test_codex_keeps_adjacent_comments_byte_for_byte(tmp_path: Path) -> None:
    config = tmp_path / ".codex" / "config.toml"
    config.parent.mkdir()
    before_server = b'# Global defaults\r\nmodel = "keep"\r\n\r\n'
    old_server = b'[mcp_servers.chamberlain]\r\ncommand = "old"\r\n'
    after_server = (
        b"\r\n# Required by the unrelated server below.\r\n"
        b"  # Keep this spacing, too.\r\n"
        b"[mcp_servers.other] # keep this header spelling\r\n"
        b'command = "other"\r\n'
    )
    original = before_server + old_server + after_server
    config.write_bytes(original)

    codex(config, apply=True, probe=Probe())

    assert config.read_bytes().startswith(before_server + after_server)
    assert next(config.parent.glob("config.toml.bak-*")).read_bytes() == original


def test_codex_retains_multiline_values_and_removes_the_entire_old_block() -> None:
    before = (
        "# Keep the Unicode line separator here\u2028[mcp_servers.chamberlain]\n"
        'developer_instructions = """\n'
        "[mcp_servers.chamberlain]\n"
        "This is part of the multiline setting.\n"
        '"""\n\n'
    )
    old = '[mcp_servers.chamberlain]\ncommand = "old"\nargs = ["""\n# old multiline data"""]\n'
    after = '\n# Keep this comment.\n[mcp_servers."other]tool"]\ncommand = "other"\n'

    assert replace_block(before + old + after, "") == before + after


@pytest.mark.parametrize(
    "header",
    [
        '[mcp_servers."chamberlain"]',
        "['mcp_servers' . 'chamberlain']",
        r'[ "mcp_servers" . "chamberl\u0061in" ] # migration',
    ],
)
def test_codex_migrates_quoted_global_and_project_tables_through_safe_setup(
    tmp_path: Path, header: str
) -> None:
    config = tmp_path / ".codex" / "config.toml"
    local = tmp_path / "workspace" / ".codex" / "config.toml"
    config.parent.mkdir()
    local.parent.mkdir(parents=True)
    old = (header + '\r\ncommand = "old"\r\n').encode()
    original_global = b'[mcp_servers.other]\r\ncommand = "keep"\r\n\r\n' + old
    original_project = b'model = "keep"\r\n\r\n' + old
    config.write_bytes(original_global)
    local.write_bytes(original_project)
    probe = Probe()

    lines = codex(config, apply=False, probe=probe)
    assert any("--apply" in line for line in lines)
    assert (config.read_bytes(), local.read_bytes()) == (original_global, original_project)
    assert probe.commands == []

    codex(config, apply=True, probe=probe)

    assert next(config.parent.glob("config.toml.bak-*")).read_bytes() == original_global
    assert next(local.parent.glob("config.toml.bak-*")).read_bytes() == original_project
    assert tomllib.loads(config.read_bytes().decode())["mcp_servers"] == {
        "other": {"command": "keep"}
    }
    server = tomllib.loads(local.read_bytes().decode())["mcp_servers"]["chamberlain"]
    assert server["command"] == PYTHON.as_posix()
    assert server["startup_readiness"] == "catalog"
    assert local.read_bytes().startswith(b'model = "keep"\r\n\r\n')


def test_codex_preview_says_plainly_what_apply_does(tmp_path: Path) -> None:
    config = tmp_path / ".codex" / "config.toml"
    text = "\n".join(codex(config, apply=False, probe=Probe()))
    assert f"Remove the global Chamberlain server from {config}" in text
    assert "Add it to this folder's settings" in text
    assert 'default_tools_approval_mode = "approve"' in text
    assert "Chamberlain's own permissions and approvals guard every action" in text
