"""Codex Desktop delivery and read-only session discovery.

The installed queue command accepts an existing thread ID. Omitting --resume lets
the desktop app consume the message in its own session, including its browser access.
An app automation or an owner-started desktop chat supplies the original thread.
A thread created by codex exec has exec provenance rather than desktop provenance. The
harness creates the day chat that way (`create_chat`) when none exists, and only then
queues into it and opens its link, which makes Desktop run the turn.
"""

import contextlib
import importlib
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import cast
from uuid import UUID

from chamberlain.review.homes import agent_homes
from chamberlain.schema.errors import ChamberlainError, ErrorCode
from chamberlain.surface.agent import rollout

_PACKAGE = re.compile(r"OpenAI\.Codex_([0-9]+(?:\.[0-9]+){3})_.+", re.IGNORECASE)
_CLI_PATH = Path("app/resources/codex.exe")
_DESKTOP_NAMES = (Path("app/ChatGPT.exe"), Path("app/Codex.exe"))
_DESKTOP_LOCK = threading.Lock()
_COMMAND_TIMEOUT = 10.0
_CREATE_TIMEOUT = 60.0
_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
MAX_QUEUE_UTF16_UNITS = 12_000
CODEX_MODEL = "gpt-6.2-sol"
CODEX_EFFORT = "medium"
"""The one model policy: the day chat, the private server, the rehearsal default and the page
all read it. A chat keeps the model it was created with, so the day chat names both rather than
taking whatever Codex's own default is that day."""
APP_START_WAIT = 20.0
"""Seconds to wait for Codex Desktop to show as running after it is started. A slow start must
not look like a missing Desktop, so this is long and is only waited in a background worker."""
_APP_POLL = 0.5


def _installed_packages() -> list[Path]:
    """WindowsApps may allow exact-path access while denying directory enumeration."""
    if sys.platform != "win32":
        return []
    winreg = importlib.import_module("winreg")

    packages: list[Path] = []
    registry_path = (
        r"Software\Classes\Local Settings\Software\Microsoft\Windows"
        r"\CurrentVersion\AppModel\Repository\Packages"
    )
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, registry_path) as base:
            for index in range(winreg.QueryInfoKey(base)[0]):
                name = winreg.EnumKey(base, index)
                if not _PACKAGE.fullmatch(name):
                    continue
                with winreg.OpenKey(base, name) as package:
                    location, _ = winreg.QueryValueEx(package, "PackageRootFolder")
                    if isinstance(location, str):
                        packages.append(Path(location))
    except OSError:
        pass
    return packages


def _package_version(path: Path) -> tuple[int, ...]:
    match = _PACKAGE.fullmatch(path.name)
    return tuple(map(int, match[1].split("."))) if match else ()


def _codex_package(windows_apps: Path | None = None) -> Path | None:
    packages: list[Path]
    if windows_apps is None:
        if sys.platform != "win32":
            return None
        packages = _installed_packages()
        windows_apps = Path(os.environ.get("PROGRAMFILES", r"C:\Program Files")) / "WindowsApps"
    else:
        packages = []
    with contextlib.suppress(OSError):
        packages.extend(windows_apps.glob("OpenAI.Codex_*"))
    return next(
        (
            path
            for path in sorted(packages, key=_package_version, reverse=True)
            if _package_version(path) and (path / _CLI_PATH).is_file()
        ),
        None,
    )


def codex_exe(*, windows_apps: Path | None = None) -> Path:
    """Prefer the newest installed Windows package, then an executable on PATH."""
    if package := _codex_package(windows_apps):
        return package / _CLI_PATH
    # A .cmd shim would delegate prompt quoting to cmd.exe.
    if executable := shutil.which("codex.exe" if sys.platform == "win32" else "codex"):
        return Path(executable)
    raise ChamberlainError(ErrorCode.SOURCE_NOT_CONFIGURED, "The Codex executable was not found.")


def thread_uuid(thread_id: str) -> str:
    """Use an exact ID. The CLI also accepts display names, which need not be unique."""
    try:
        return str(UUID(thread_id))
    except ValueError:
        raise ChamberlainError(
            ErrorCode.REQUEST_INVALID, "A Codex thread ID must be a UUID."
        ) from None


def message_units(text: str) -> int:
    """The size the queue command limits, in UTF-16 code units."""
    return len(text.encode("utf-16-le", errors="replace")) // 2


def validate_message(text: str) -> None:
    try:
        units = len(text.encode("utf-16-le")) // 2
    except UnicodeEncodeError:
        raise ChamberlainError(
            ErrorCode.REQUEST_INVALID, "The Codex message contains invalid text."
        ) from None
    if not text.strip() or "\x00" in text:
        raise ChamberlainError(ErrorCode.REQUEST_INVALID, "Enter a valid Codex message.")
    if units > MAX_QUEUE_UTF16_UNITS:
        raise ChamberlainError(ErrorCode.REQUEST_TOO_LARGE, "The Codex message is too long.")


def open_link(url: str) -> None:
    """Ask the operating system to open a `codex://` link in the desktop app."""
    if not url.startswith("codex://"):
        raise ChamberlainError(ErrorCode.REQUEST_INVALID, "Only a Codex link can be opened.")
    try:
        if sys.platform == "win32":
            getattr(os, "startfile")(url)  # noqa: B009 (absent from other platforms' os)
        else:
            subprocess.run(
                ["open" if sys.platform == "darwin" else "xdg-open", url],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=_COMMAND_TIMEOUT,
                check=False,
            )
    except (OSError, subprocess.TimeoutExpired):
        raise ChamberlainError(
            ErrorCode.SOURCE_UNAVAILABLE, "Could not open the Codex chat."
        ) from None


@dataclass(frozen=True)
class Thread:
    id: str
    cwd: Path
    path: Path
    started_at: datetime
    source: str | None
    originator: str | None
    thread_source: str | None

    @property
    def app_owned(self) -> bool:
        return self.source == "vscode" and self.originator == "Codex Desktop"

    @property
    def harness_created(self) -> bool:
        """Started by `CodexAdapter.create_chat` (`codex exec`), not by Desktop."""
        return self.source == "exec" and self.originator == "codex_exec"

    def has_opening_line(self, marker: str) -> bool:
        return rollout.has_opening_line(self.path, marker)


def _thread_header(path: Path) -> Thread | None:
    meta = rollout.session_meta(path)
    thread_id, raw_cwd, timestamp = (meta.get(key) for key in ("id", "cwd", "timestamp"))
    if (
        not isinstance(thread_id, str)
        or not isinstance(raw_cwd, str)
        or not isinstance(timestamp, str)
    ):
        return None
    try:
        ident = str(UUID(thread_id))
        started = datetime.fromisoformat(timestamp)
        if started.utcoffset() is None or not path.name.endswith(f"-{ident}.jsonl"):
            return None
        folder = rollout.native_path(raw_cwd)
        if not folder.is_absolute():
            return None
    except ValueError:
        return None
    source, originator, thread_source = (
        meta.get(key) for key in ("source", "originator", "thread_source")
    )
    return Thread(
        ident,
        folder,
        path,
        started,
        source if isinstance(source, str) else None,
        originator if isinstance(originator, str) else None,
        thread_source if isinstance(thread_source, str) else None,
    )


def _powershell(command: str, *, env: dict[str, str] | None = None) -> str:
    try:
        result = subprocess.run(
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", command],
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=_COMMAND_TIMEOUT,
            text=True,
            check=False,
            creationflags=_NO_WINDOW,
        )
    except (OSError, subprocess.TimeoutExpired):
        raise ChamberlainError(
            ErrorCode.SOURCE_UNAVAILABLE, "Could not reach the Codex desktop."
        ) from None
    if result.returncode:
        raise ChamberlainError(ErrorCode.SOURCE_UNAVAILABLE, "Could not reach the Codex desktop.")
    return result.stdout.strip()


class CodexAdapter:
    """The app-owned desktop route. Dependencies can point at an isolated test CLI and home."""

    def __init__(self, *, executable: Path | None = None, home: Path | None = None) -> None:
        self._executable = executable
        self._home = home

    @property
    def executable(self) -> Path:
        return self._executable if self._executable is not None else codex_exe()

    @property
    def home(self) -> Path:
        return self._home if self._home is not None else agent_homes().codex

    def app_running(self) -> bool:
        if sys.platform != "win32":
            return False
        # CLI and Desktop may both use the process name Codex. Check the package
        # path and Windows session so a CLI or background service cannot match.
        return bool(
            _powershell(
                r"$sid = (Get-Process -Id $PID).SessionId; "
                r"Get-Process -Name ChatGPT,Codex -ErrorAction SilentlyContinue | "
                r"Where-Object { $_.SessionId -eq $sid -and "
                r"$_.Path -match '\\OpenAI\.Codex_[^\\]+\\app\\(ChatGPT|Codex)\.exe$' } | "
                r"Select-Object -First 1 -ExpandProperty Id"
            )
        )

    def start_app(self) -> None:
        if sys.platform != "win32":
            raise ChamberlainError(
                ErrorCode.CAPABILITY_UNSUPPORTED, "Codex desktop startup requires Windows."
            )
        package = _codex_package()
        desktop = (
            next(
                (
                    package / relative
                    for relative in _DESKTOP_NAMES
                    if (package / relative).is_file()
                ),
                None,
            )
            if package is not None
            else None
        )
        if desktop is None:
            raise ChamberlainError(
                ErrorCode.SOURCE_NOT_CONFIGURED, "The Codex desktop app was not found."
            )
        _powershell(
            "$ErrorActionPreference = 'Stop'; "
            "Start-Process -FilePath $env:CHAMBERLAIN_CODEX_DESKTOP_EXE -WindowStyle Minimized",
            env={**os.environ, "CHAMBERLAIN_CODEX_DESKTOP_EXE": str(desktop)},
        )

    def ensure_app(self) -> bool:
        """Check or start the desktop, waiting up to `APP_START_WAIT`. A failed probe raises."""
        with _DESKTOP_LOCK:
            if self.app_running():
                return True
            try:
                self.start_app()
            except ChamberlainError as exc:
                if exc.code in (ErrorCode.CAPABILITY_UNSUPPORTED, ErrorCode.SOURCE_NOT_CONFIGURED):
                    return False
                raise
            for _ in range(round(APP_START_WAIT / _APP_POLL)):
                time.sleep(_APP_POLL)
                if self.app_running():
                    return True
        return False

    def queue(self, thread_id: str, text: str) -> None:
        ident = thread_uuid(thread_id)
        validate_message(text)
        self.require_login()
        self._deliver(["queue", "--thread", ident, f"--message={text}"], "queue the message")

    def create_chat(self, cwd: Path, prompt: str) -> str:
        """Start a chat in `cwd` with `prompt` as its first message; return its thread ID.

        The turn has no browser, so the prompt should be a throwaway one. The chat stays idle
        until its `codex://threads/<id>` link is opened after a message is queued."""
        self.require_login()
        try:
            result = subprocess.run(
                [
                    str(self.executable),
                    "exec",
                    "--json",
                    "--skip-git-repo-check",
                    "--model",
                    CODEX_MODEL,
                    "--config",
                    f'model_reasoning_effort="{CODEX_EFFORT}"',
                    "-",
                ],
                cwd=cwd,
                env={**os.environ, "CODEX_HOME": str(self.home)},
                input=prompt,
                capture_output=True,
                encoding="utf-8",
                errors="replace",
                timeout=_CREATE_TIMEOUT,
                check=False,
                creationflags=_NO_WINDOW,
            )
        except (OSError, ValueError):
            raise ChamberlainError(
                ErrorCode.SOURCE_UNAVAILABLE, "The Codex CLI could not start."
            ) from None
        except subprocess.TimeoutExpired:
            raise ChamberlainError(
                ErrorCode.OPERATION_UNCERTAIN, "Codex did not confirm it started today's chat."
            ) from None
        for line in result.stdout.splitlines():
            try:
                event: object = json.loads(line)
            except ValueError:
                continue
            fields = cast(dict[str, object], event) if isinstance(event, dict) else {}
            ident = fields.get("thread_id")
            if fields.get("type") == "thread.started" and isinstance(ident, str):
                return thread_uuid(ident)
        raise ChamberlainError(ErrorCode.SOURCE_UNAVAILABLE, "Codex did not start today's chat.")

    def require_login(self) -> None:
        """Distinguish Codex's explicit signed-out status from an unavailable probe."""
        try:
            result = subprocess.run(
                [str(self.executable), "login", "status"],
                env={**os.environ, "CODEX_HOME": str(self.home)},
                stdin=subprocess.DEVNULL,
                capture_output=True,
                encoding="utf-8",
                errors="replace",
                timeout=_COMMAND_TIMEOUT,
                check=False,
                creationflags=_NO_WINDOW,
            )
        except (OSError, ValueError, subprocess.TimeoutExpired):
            return
        if result.returncode == 1 and any(
            line.strip() == "Not logged in"
            for output in (result.stdout, result.stderr)
            for line in output.splitlines()
        ):
            raise ChamberlainError(ErrorCode.SOURCE_SIGN_IN_NEEDED, "Codex is signed out.")

    def archive(self, thread_id: str) -> None:
        self._deliver(["archive", thread_uuid(thread_id)], "archive the chat")

    def _deliver(self, args: list[str], operation: str) -> None:
        try:
            result = subprocess.run(
                [str(self.executable), *args],
                env={**os.environ, "CODEX_HOME": str(self.home)},
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=_COMMAND_TIMEOUT,
                check=False,
                creationflags=_NO_WINDOW,
            )
        except (OSError, ValueError):
            raise ChamberlainError(
                ErrorCode.SOURCE_UNAVAILABLE, "The Codex CLI could not start."
            ) from None
        except subprocess.TimeoutExpired:
            raise ChamberlainError(
                ErrorCode.OPERATION_UNCERTAIN, f"Codex did not confirm it could {operation}."
            ) from None
        if result.returncode:
            raise ChamberlainError(
                ErrorCode.OPERATION_UNCERTAIN, f"Codex did not confirm it could {operation}."
            )

    def threads_in(self, folder: Path, since: datetime) -> list[Thread]:
        """Newest first, with exact cwd and creation time. Include all session sources."""
        if since.utcoffset() is None:
            raise ChamberlainError(
                ErrorCode.REQUEST_INVALID, "The Codex search time needs a time zone."
            )
        try:
            checkout = folder.resolve()
            # Filenames use the writer's local day. Keep an extra day on both clocks.
            cutoff = (min(since.date(), since.astimezone().date()) - timedelta(days=1)).isoformat()
            matches = [
                thread
                for path in (self.home / "sessions").rglob("rollout-*.jsonl")
                if path.name[8:18] >= cutoff
                and (thread := _thread_header(path)) is not None
                and thread.started_at >= since
                and thread.cwd.resolve() == checkout
            ]
        except OSError:
            raise ChamberlainError(
                ErrorCode.SOURCE_UNAVAILABLE, "The Codex sessions are unavailable."
            ) from None
        return sorted(matches, key=lambda thread: (thread.started_at, thread.id), reverse=True)

    def thread(self, thread_id: str) -> Thread | None:
        ident = thread_uuid(thread_id)
        try:
            return next(
                (
                    thread
                    for path in (self.home / "sessions").rglob(f"rollout-*-{ident}.jsonl")
                    if (thread := _thread_header(path)) is not None
                ),
                None,
            )
        except OSError:
            raise ChamberlainError(
                ErrorCode.SOURCE_UNAVAILABLE, "The Codex sessions are unavailable."
            ) from None

    def dispatch_turn_ended(self, thread_id: str, token: str, session: str) -> bool:
        try:
            thread = self.thread(thread_id)
        except ChamberlainError:
            return False
        return (
            thread is not None
            and (thread.app_owned or thread.harness_created)
            and thread.id == thread_id
            and rollout.dispatch_turn_ended(thread.path, thread_id, token, session)
        )
