"""Explicit fallback for a single turn when the desktop app is unavailable.

The caller checks desktop availability before choosing this route. After a queue
attempt, the caller must reconcile the delivery instead of starting another turn.
The fallback uses a fresh loopback listener and Codex's automatic approval reviewer.
"""

import contextlib
import json
import os
import queue
import re
import secrets
import subprocess
import tempfile
import threading
from pathlib import Path

from chamberlain.connections.agent_setup import server_command
from chamberlain.connectors.thunderbird.native_host import private_directory
from chamberlain.schema.errors import ChamberlainError, ErrorCode
from chamberlain.surface.agent.codex import CODEX_EFFORT, CODEX_MODEL, thread_uuid, validate_message

_TOKEN_ENV = "CHAMBERLAIN_CODEX_CAPABILITY_TOKEN"
_START_TIMEOUT = 20.0
_TURN_TIMEOUT = 300.0
_STOP_TIMEOUT = 5.0
_ADDRESS = re.compile(rb"(?m)^ +listening on: (ws://127\.0\.0\.1:[1-9][0-9]{0,4}) *\r?\n")
_BROWSER_ENV = ("BROWSER_USE_ACCESS_PIPE_PATH", "BROWSER_USE_ACCESS_VERIFYING_IDENTITY")
_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def _start_command(executable: Path, root: Path, token_file: Path) -> list[str]:
    command = [
        str(executable),
        "app-server",
        "--listen",
        "ws://127.0.0.1:0",
        "--ws-auth",
        "capability-token",
        "--ws-token-file",
        str(token_file),
    ]
    mcp_command = server_command(root)
    overrides: dict[str, str | bool | list[str]] = {
        "model": CODEX_MODEL,
        "model_reasoning_effort": CODEX_EFFORT,
        "sandbox_mode": "workspace-write",
        "approval_policy": "on-request",
        "approvals_reviewer": "auto_review",
        "mcp_servers.chamberlain.command": mcp_command[0],
        "mcp_servers.chamberlain.args": mcp_command[1:],
        "mcp_servers.chamberlain.env.PYTHONPATH": str(Path(__file__).resolve().parents[3]),
        "mcp_servers.chamberlain.default_tools_approval_mode": "approve",
        "mcp_servers.chamberlain.required": True,
        "mcp_servers.chamberlain.startup_readiness": "catalog",
    }
    for key, value in overrides.items():
        command.extend(("-c", f"{key}={json.dumps(value)}"))
    return command


def _read_address(fd: int, ready: queue.SimpleQueue[str | None]) -> None:
    """Read the child's banner for the port it bound, then drain all other output."""
    pending: bytes | None = b""
    try:
        while data := os.read(fd, 4096):
            if pending is not None:
                pending += data
                if match := _ADDRESS.search(pending):
                    ready.put(match[1].decode("ascii"))
                    pending = None
                else:
                    pending = pending[-4096:]
    except OSError:
        pass
    finally:
        os.close(fd)
        ready.put(None)


def _server_address(fd: int) -> str:
    ready: queue.SimpleQueue[str | None] = queue.SimpleQueue()
    threading.Thread(target=_read_address, args=(os.dup(fd), ready), daemon=True).start()
    try:
        address = ready.get(timeout=_START_TIMEOUT)
    except queue.Empty:
        address = None
    if address is None:
        raise ChamberlainError(
            ErrorCode.SOURCE_UNAVAILABLE, "The private Codex server did not start."
        )
    return address


def _stop_server(server: subprocess.Popen[bytes]) -> None:
    if server.poll() is None:
        with contextlib.suppress(OSError):
            server.terminate()
        try:
            server.wait(timeout=_STOP_TIMEOUT)
        except subprocess.TimeoutExpired:
            server.kill()
            server.wait(timeout=_STOP_TIMEOUT)
    if server.stderr is not None:
        server.stderr.close()


def _resume(
    executable: Path,
    checkout: Path,
    address: str,
    ident: str,
    text: str,
    environment: dict[str, str],
) -> None:
    try:
        client = subprocess.run(
            [
                str(executable),
                "exec",
                "--remote",
                address,
                "--remote-auth-token-env",
                _TOKEN_ENV,
                "resume",
                ident,
                "-",
            ],
            cwd=checkout,
            env=environment,
            input=text,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            encoding="utf-8",
            timeout=_TURN_TIMEOUT,
            check=False,
            creationflags=_NO_WINDOW,
        )
    except OSError:
        raise ChamberlainError(
            ErrorCode.SOURCE_UNAVAILABLE, "The private Codex client could not start."
        ) from None
    except subprocess.TimeoutExpired:
        raise _uncertain() from None
    if client.returncode:
        raise _uncertain()


def _uncertain() -> ChamberlainError:
    return ChamberlainError(
        ErrorCode.OPERATION_UNCERTAIN, "The private Codex server did not confirm the turn."
    )


def run_remote(
    executable: Path,
    checkout: Path,
    run_dir: Path,
    text: str,
    *,
    thread_id: str,
    codex_home: Path | None = None,
) -> None:
    """Resume an existing chat on a private server and wait for the bounded turn.

    The prompt goes over stdin. The capability token exists in a private directory
    under the data root's run directory and in the remote client's environment.
    """
    ident = thread_uuid(thread_id)
    validate_message(text)

    # A private process never receives the desktop browser trust credentials.
    environment = {
        key: value for key, value in os.environ.items() if key not in (*_BROWSER_ENV, _TOKEN_ENV)
    }
    if codex_home is not None:
        environment["CODEX_HOME"] = str(codex_home)
    server: subprocess.Popen[bytes] | None = None
    turn_attempted = False
    try:
        runtime = run_dir.resolve()
        runtime.mkdir(exist_ok=True, parents=True)
        with tempfile.TemporaryDirectory(prefix="codex-fallback-", dir=runtime) as directory:
            private = Path(directory)
            private_directory(private)
            token = secrets.token_urlsafe(32)
            token_file = private / "capability"
            token_file.write_text(token, encoding="ascii")
            server = subprocess.Popen(
                _start_command(executable, runtime.parent, token_file),
                cwd=checkout,
                env=environment,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE,
                creationflags=_NO_WINDOW,
            )
            try:
                if server.stderr is None:
                    raise ChamberlainError(
                        ErrorCode.SOURCE_UNAVAILABLE, "The private Codex server did not start."
                    )
                address = _server_address(server.stderr.fileno())
                turn_attempted = True
                _resume(
                    executable, checkout, address, ident, text, {**environment, _TOKEN_ENV: token}
                )
            finally:
                _stop_server(server)
    except (OSError, subprocess.TimeoutExpired):
        if turn_attempted:
            raise _uncertain() from None
        raise ChamberlainError(
            ErrorCode.SOURCE_UNAVAILABLE, "The private Codex server could not start."
        ) from None
