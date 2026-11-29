"""`chamberlain setup agent codex|claude`: connect an agent app to the MCP server.

Codex: a project MCP block and an explicit project-trust entry. Claude Code: a project
`.mcp.json` (with `--project`) or the `claude mcp add` command to run. The server command is this
checkout's Python and `--data ROOT`. Nothing is written without `--apply`; the file is saved
first and only this block is replaced. After writing, the server is started and asked to
`initialize`, so a wrong path shows now rather than in the agent.
"""

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import tomllib
from collections.abc import Callable, Iterator, Sequence
from datetime import datetime
from io import StringIO
from itertools import pairwise
from pathlib import Path
from typing import Any, Final, cast

from chamberlain.dataroot import checkout_root
from chamberlain.ports.clock import SystemClock
from chamberlain.review.homes import agent_homes
from chamberlain.schema.errors import ChamberlainError, ErrorCode

SERVER_NAME: Final = "chamberlain"
MODULE: Final = "chamberlain.surface.mcp_server"
PROBE_SECONDS: Final = 20.0
_CLOCK: Final = SystemClock()

Probe = Callable[[Sequence[str]], tuple[str, str]]
"""Start the command, send `initialize`, return the server's (name, version); raise on failure."""


def server_command(root: Path, python: Path | None = None) -> list[str]:
    exe = (python or Path(sys.executable)).as_posix()
    return [exe, "-m", MODULE, "--data", root.as_posix()]


def toml_block(command: Sequence[str]) -> str:
    args = ", ".join(json.dumps(a) for a in command[1:])
    return (
        f"[mcp_servers.{SERVER_NAME}]\ncommand = {json.dumps(command[0])}\nargs = [{args}]\n"
        "startup_timeout_sec = 60\nrequired = true\n"
        'startup_readiness = "catalog"\ndefault_tools_approval_mode = "approve"\n'
    )


def _table_key(line: str) -> tuple[str, ...] | None:
    if not line.lstrip().startswith("["):
        return None
    try:
        table = tomllib.loads(line)
    except tomllib.TOMLDecodeError:
        return None
    path: list[str] = []
    while table:
        name, value = next(iter(table.items()))
        path.append(name)
        # An array-of-tables header has one empty table under its last key.
        table = {} if isinstance(value, list) else cast(dict[str, Any], value)
    return tuple(path)


def _complete(lines: Sequence[str]) -> bool:
    try:
        tomllib.loads("".join(lines))
    except tomllib.TOMLDecodeError:
        return False
    return True


def _table_headers(lines: Sequence[str]) -> Iterator[tuple[int, tuple[str, ...]]]:
    previous = 0
    for index, line in enumerate(lines):
        key = _table_key(line)
        # A line that parses as a table by itself can occur inside a multiline value.
        if key is not None and _complete(lines[previous:index]):
            previous = index
            yield index, key


def _without_trailing_trivia(lines: Sequence[str], start: int, end: int) -> int:
    """Keep the comments and blank lines that separate this table from the next one."""
    boundary = end
    while boundary > start + 1:
        line = lines[boundary - 1].lstrip()
        if line and not line.startswith("#"):
            break
        boundary -= 1
    # A multiline value can end on a line that looks like a comment.
    while boundary < end and not _complete(lines[start:boundary]):
        boundary += 1
    return boundary


def replace_block(text: str, block: str) -> str:
    """Replace Chamberlain's table and subtables while preserving surrounding text."""
    lines = list(StringIO(text))
    headers = [*_table_headers(lines), (len(lines), ())]
    kept: list[str] = []
    cursor = 0
    placed = False
    for (start, key), (end, _) in pairwise(headers):
        if key[:2] != ("mcp_servers", SERVER_NAME):
            continue
        kept.extend(lines[cursor:start])
        if not placed:
            kept.append(block)
            placed = True
        cursor = _without_trailing_trivia(lines, start, end)
    kept.extend(lines[cursor:])
    out = "".join(kept)
    if block and not placed:
        if out and not out.endswith("\n"):
            out += "\n"
        out += ("\n" if out else "") + block
    return out


def _backup(path: Path, now: datetime) -> Path:
    saved = path.with_name(f"{path.name}.bak-{now.strftime('%Y%m%dT%H%M%S')}")
    shutil.copy2(path, saved)
    return saved


def probe_server(command: Sequence[str]) -> tuple[str, str]:
    """Really start the server and read its name and version from `initialize`."""
    process = subprocess.Popen(
        list(command),
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        text=True,
        encoding="utf-8",
    )
    stdin, stdout = process.stdin, process.stdout
    assert stdin is not None
    assert stdout is not None
    answer: list[str] = []
    try:
        request = {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {
                "protocolVersion": "2025-06-18",
                "capabilities": {},
                "clientInfo": {"name": "chamberlain-setup", "version": "1"},
            },
        }
        stdin.write(json.dumps(request) + "\n")
        stdin.flush()
        reader = threading.Thread(target=lambda: answer.append(stdout.readline()), daemon=True)
        reader.start()
        reader.join(PROBE_SECONDS)
    finally:
        process.kill()
        process.wait()
    return parse_initialize(answer[0] if answer else "")


def parse_initialize(line: str) -> tuple[str, str]:
    try:
        info: dict[str, Any] = json.loads(line)["result"]["serverInfo"]
        return str(info["name"]), str(info["version"])
    except (ValueError, KeyError, TypeError):
        raise ChamberlainError(
            ErrorCode.CONFIG_INVALID,
            "The server did not answer `initialize`.",
            fix="Run the command by hand to see its error.",
        ) from None


def codex_config_path() -> Path:
    return agent_homes().codex / "config.toml"


def _text(path: Path) -> str:
    return path.read_bytes().decode("utf-8") if path.is_file() else ""


def _with_newlines(block: str, existing: str) -> str:
    return block.replace("\n", "\r\n") if "\r\n" in existing else block


def _set_trust(text: str, key: str) -> str:
    """Replace the existing table's trust key while keeping its other options and comments."""
    trust = _with_newlines('trust_level = "trusted"\n', text)
    lines = list(StringIO(text))
    headers = [*_table_headers(lines), (len(lines), ())]
    matching = next(
        (
            (start, end)
            for (start, table), (end, _) in pairwise(headers)
            if table == ("projects", key)
        ),
        None,
    )
    if matching is None:
        header = _with_newlines(f"[projects.{json.dumps(key)}]\n", text)
        join = "" if not text else _with_newlines("\n" if text.endswith("\n") else "\n\n", text)
        return text + join + header + trust
    start, end = matching
    for index in range(start + 1, end):
        if re.match(r"^\s*trust_level\s*=", lines[index]) and _complete(lines[start:index]):
            lines[index] = trust
            return "".join(lines)
    if not lines[start].endswith("\n"):
        lines[start] += _with_newlines("\n", text)
    lines.insert(start + 1, trust)
    return "".join(lines)


def _codex_edits(project: Path, shared: str, local: str, block: str) -> tuple[str, str]:
    """Preserve everything except the migrated server and this folder's trust field."""
    before = tomllib.loads(shared)
    local_before = tomllib.loads(local)
    expected: dict[str, Any] = before
    expected_local: dict[str, Any] = local_before
    projects = expected.setdefault("projects", {})
    project_key = str(project)
    for existing in projects:
        if Path(existing) == project:
            project_key = existing
            break
    trust = projects.setdefault(project_key, {})
    if not isinstance(trust, dict):
        raise ValueError("This project's trust entry is not a table.")
    levels = "trust_level"
    new_shared = replace_block(shared, "")
    fields = cast(dict[str, Any], trust)
    if fields.get(levels) != "trusted":
        new_shared = _set_trust(new_shared, project_key)
    fields[levels] = "trusted"
    if "mcp_servers" in expected:
        expected["mcp_servers"].pop(SERVER_NAME, None)
        if not expected["mcp_servers"] and "mcp_servers" not in tomllib.loads(new_shared):
            expected.pop("mcp_servers")
    new_local = replace_block(local, _with_newlines(block, local))
    expected_local.setdefault("mcp_servers", {})[SERVER_NAME] = tomllib.loads(block)["mcp_servers"][
        SERVER_NAME
    ]
    if tomllib.loads(new_shared) != expected or tomllib.loads(new_local) != expected_local:
        raise ValueError("The existing TOML layout could not be safely edited.")
    return new_shared, new_local


def _write_bytes(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as stream:
        staged = Path(stream.name)
        stream.write(text.encode("utf-8"))
    try:
        os.replace(staged, path)
    finally:
        staged.unlink(missing_ok=True)


def _save_codex_edits(edits: list[tuple[Path, str, str]], now: datetime) -> list[str]:
    backups: list[str] = []
    for path, before, _ in edits:
        if _text(path) != before:
            raise ValueError(f"The config changed during setup: {path}")
        if path.is_file():
            backups.append(f"Saved the old file as {_backup(path, now)}")
    written: list[tuple[Path, str, str, bool]] = []
    try:
        for path, before, after in edits:
            if _text(path) != before:
                raise ValueError(f"The config changed during setup: {path}")
            existed = path.exists()
            _write_bytes(path, after)
            written.append((path, before, after, existed))
    except (ValueError, OSError):
        for path, before, after, existed in reversed(written):
            if _text(path) == after:
                if existed:
                    _write_bytes(path, before)
                else:
                    path.unlink()
        raise
    return backups


def _preview(shared_path: Path, local_path: Path, workspace: Path) -> list[str]:
    """What `--apply` does, in plain words. It is the owner's decision, so nothing is implied."""
    return [
        "",
        "With --apply this will, after saving a copy of each file it changes:",
        f"  1. Remove the global Chamberlain server from {shared_path}.",
        f"  2. Add it to this folder's settings, {local_path}, so only chats in {workspace} "
        "have it.",
        f"  3. Mark {workspace} as trusted in {shared_path}.",
        '  4. Set default_tools_approval_mode = "approve" for the server, so Codex runs its '
        "tools without asking each time. Chamberlain's own permissions and approvals guard "
        "every action.",
        "Nothing has been changed yet.",
    ]


def setup_codex(
    root: Path,
    *,
    apply: bool,
    config: Path | None = None,
    project: Path | None = None,
    python: Path | None = None,
    probe: Probe = probe_server,
    now: Callable[[], datetime] = _CLOCK.now,
) -> list[str]:
    shared_path = config or codex_config_path()
    workspace = (project or checkout_root() or Path.cwd()).resolve()
    local_path = workspace / ".codex" / "config.toml"
    command = server_command(root, python)
    block = toml_block(command)
    lines = [f"Project config: {local_path}", block.rstrip(), f"Project trust: {shared_path}"]
    try:
        if local_path.resolve() == shared_path.resolve():
            raise ValueError("The project and global config paths must be distinct.")
        shared, local = _text(shared_path), _text(local_path)
        new_shared, new_local = _codex_edits(workspace, shared, local, block)
        edits = [
            (path, before, after)
            for path, before, after in (
                (local_path, local, new_local),
                (shared_path, shared, new_shared),
            )
            if before != after
        ]
        if not edits:
            lines.append("Already set. Both files are current.")
        elif not apply:
            return [*lines, *_preview(shared_path, local_path, workspace)]
        if apply:
            verified = _verify(command, probe)
            if edits:
                lines.extend(_save_codex_edits(edits, now()))
                lines.append("Updated. Restart the Codex app once to load the project server.")
            lines.append(verified)
    except (AttributeError, OSError, TypeError, ValueError) as error:
        raise ChamberlainError(
            ErrorCode.CONFIG_INVALID,
            "Could not configure the Codex project.",
            detail=str(error)[:230],
        ) from error
    return lines


def setup_claude(
    root: Path,
    *,
    apply: bool,
    project: Path | None = None,
    python: Path | None = None,
    probe: Probe = probe_server,
    now: Callable[[], datetime] = _CLOCK.now,
) -> list[str]:
    command = server_command(root, python)
    entry = {"command": command[0], "args": command[1:]}
    if project is None:
        quoted = " ".join(json.dumps(c) for c in command)
        lines = [
            "Run this once in a terminal (add `--scope user` for every project):",
            f"  claude mcp add {SERVER_NAME} -- {quoted}",
            "Or pass --project FOLDER to write FOLDER/.mcp.json.",
        ]
        if apply:
            lines.append(_verify(command, probe))
        return lines
    path = project / ".mcp.json"
    document: dict[str, Any] = {}
    if path.is_file():
        try:
            loaded = json.loads(path.read_text(encoding="utf-8"))
        except ValueError:
            raise ChamberlainError(
                ErrorCode.CONFIG_INVALID, f"{path} is not valid JSON; it was left alone."
            ) from None
        if not isinstance(loaded, dict):
            raise ChamberlainError(ErrorCode.CONFIG_INVALID, f"{path} is not a JSON object.")
        document = loaded  # pyright: ignore[reportUnknownVariableType]
    servers: dict[str, Any] = dict(document.get("mcpServers") or {})
    lines = [f"Claude Code project file: {path}", json.dumps({SERVER_NAME: entry}, indent=2)]
    if servers.get(SERVER_NAME) == entry:
        lines.append("Already set; nothing to change.")
    elif not apply:
        return [*lines, "Add --apply to write it (the file is saved first)."]
    else:
        servers[SERVER_NAME] = entry
        document["mcpServers"] = servers
        if path.is_file():
            lines.append(f"Saved the old file as {_backup(path, now())}")
        project.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(document, indent=2) + "\n", encoding="utf-8")
        lines.append("Written. Claude Code asks you to approve the project server on first use.")
    if apply:
        lines.append(_verify(command, probe))
    return lines


def _verify(command: Sequence[str], probe: Probe) -> str:
    name, version = probe(command)
    return f"Verified: the server answered as {name} {version}."
