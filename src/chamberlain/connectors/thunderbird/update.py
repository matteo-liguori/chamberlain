"""Update the installed add-on by replacing its file in the Thunderbird profile.

The owner's rule (2026-11-25): an update never goes through the Add-ons Manager, which hung
mid-install; Thunderbird is closed normally, the built package replaces
`<profile>/extensions/<add-on id>.xpi`, and Thunderbird picks up the changed file when it
starts. Only a profile that already has the add-on is touched: a first install still goes
through the Add-ons Manager once (Thunderbird would hold a dropped-in new add-on disabled).
"""

import configparser
import os
import platform
import shutil
import subprocess
import sys
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Final, Protocol

from chamberlain.connectors.thunderbird.client import BridgeClient, RuntimeConnector
from chamberlain.connectors.thunderbird.protocol import Command, StatusArgs
from chamberlain.connectors.thunderbird.setup import EXTENSION_ID, addon_version, build_package
from chamberlain.ports.clock import SystemClock
from chamberlain.schema.errors import ChamberlainError, ErrorCode

TRAY_PREFS: Final = ("mail.closeToTray", "mail.closeToTray.startInTray")
"""Thunderbird's own settings: it starts in the system tray, and closing its window keeps it
there. A real quit then goes through the add-on (`Command.QUIT`), as File > Quit does."""
_OLD_TRAY_PREF: Final = "mail.minimizeToTray"
"""Set by Chamberlain for a day; current Thunderbird only migrates it. Removed."""

CLOSE_WAIT_SECONDS: Final = 60
CLOSE_RETRY_SECONDS: Final = 10
"""A graceful close sometimes needs a second request; it is repeated this often while waiting."""


CLOSED_MARKER: Final = "thunderbird-closed"
"""A file under `run/` holding the time Thunderbird was closed on purpose."""
CLOSED_FOR: Final = timedelta(hours=12)
"""The scheduled tick leaves Thunderbird closed for this long after a deliberate close."""
_CLOCK: Final = SystemClock()


def mark_closed(run_dir: Path, now: datetime) -> None:
    run_dir.mkdir(parents=True, exist_ok=True)
    (run_dir / CLOSED_MARKER).write_text(now.isoformat(), encoding="utf-8")


def clear_closed(run_dir: Path) -> None:
    (run_dir / CLOSED_MARKER).unlink(missing_ok=True)


def closed_on_purpose(run_dir: Path, now: datetime) -> bool:
    """True while a deliberate close is under 12 hours old and `thunderbird start` has not run."""
    try:
        closed = datetime.fromisoformat((run_dir / CLOSED_MARKER).read_text("utf-8").strip())
    except (OSError, ValueError):
        return False
    return closed.utcoffset() is not None and timedelta(0) <= now - closed < CLOSED_FOR


class Desktop(Protocol):
    """The few things the update does to the running Thunderbird."""

    def running(self) -> bool: ...
    def close(self) -> None:
        """Ask Thunderbird to quit normally (never a forced kill)."""
        ...

    def start(self) -> None: ...


def close_and_wait(
    desktop: Desktop,
    *,
    sleep: Callable[[float], None] = time.sleep,
    wait_seconds: int = CLOSE_WAIT_SECONDS,
) -> bool:
    """Ask Thunderbird to quit normally, asking again every few seconds, and wait for it.

    Returns True once it is no longer running, False when it is still there after the wait.
    Never a forced kill.
    """
    if not desktop.running():
        return True
    desktop.close()
    waited = 0
    while desktop.running():
        if waited >= wait_seconds:
            return False
        sleep(1)
        waited += 1
        if waited % CLOSE_RETRY_SECONDS == 0 and desktop.running():
            desktop.close()
    return True


def control(
    action: str,
    desktop: Desktop,
    *,
    sleep: Callable[[float], None] = time.sleep,
    run_dir: Path | None = None,
    now: Callable[[], datetime] = _CLOCK.now,
) -> tuple[int, str]:
    """`thunderbird close|start|status` for setup steps: (exit status, one line to print).

    With `run_dir`, a close writes the "closed on purpose" marker that stops the scheduled tick
    from starting Thunderbird again, and a start removes it.
    """
    running = desktop.running()
    if action == "status":
        return 0, "Thunderbird is running." if running else "Thunderbird is not running."
    if action == "close":
        if close_and_wait(desktop, sleep=sleep):
            if run_dir is not None:
                mark_closed(run_dir, now())
            return 0, "Thunderbird is closed."
        return 1, "Thunderbird did not close within a minute; answer any question it shows."
    if run_dir is not None:
        clear_closed(run_dir)
    if running:
        return 0, "Thunderbird is already running."
    desktop.start()
    return 0, "Thunderbird started."


def thunderbird_home() -> Path:
    """Where Thunderbird keeps `profiles.ini` on this platform."""
    system = platform.system()
    if system == "Windows":
        return Path(os.environ["APPDATA"]) / "Thunderbird"
    if system == "Darwin":
        return Path.home() / "Library" / "Thunderbird"
    return Path.home() / ".thunderbird"


def profiles(home: Path) -> list[Path]:
    """Every profile directory `profiles.ini` names."""
    ini = home / "profiles.ini"
    if not ini.is_file():
        return []
    parser = configparser.ConfigParser(interpolation=None)
    parser.read(ini, encoding="utf-8")
    found: list[Path] = []
    for section in parser.sections():
        if not section.startswith("Profile") or "Path" not in parser[section]:
            continue
        raw = parser[section]["Path"]
        relative = parser[section].get("IsRelative", "1") == "1"
        found.append((home / raw) if relative else Path(raw))
    return found


def ensure_tray(home: Path) -> list[Path]:
    """Turn on start-in-tray in every profile that has the add-on, while Thunderbird is closed
    (it rewrites prefs.js when it quits). Returns the profiles changed."""
    wanted = [f'user_pref("{name}", true);' for name in TRAY_PREFS]
    names = (*TRAY_PREFS, _OLD_TRAY_PREF)
    changed: list[Path] = []
    for profile in profiles(home):
        prefs = profile / "prefs.js"
        if not (profile / "extensions" / f"{EXTENSION_ID}.xpi").is_file() or not prefs.is_file():
            continue
        lines = prefs.read_text("utf-8").splitlines()
        kept = [line for line in lines if not any(f'"{name}"' in line for name in names)]
        if [line for line in lines if line not in kept] == wanted:
            continue
        backup = prefs.with_name(prefs.name + ".chamberlain-backup")
        if not backup.exists():
            shutil.copy2(prefs, backup)
        prefs.write_text("".join(f"{line}\n" for line in [*kept, *wanted]), "utf-8")
        changed.append(profile)
    return changed


@dataclass
class UpdateReport:
    version: str
    updated: list[Path] = field(default_factory=lambda: list[Path]())
    restarted: bool = False

    def lines(self) -> list[str]:
        if not self.updated:
            return [f"Add-on {self.version} built; no profile has it installed yet."]
        lines = [f"Add-on {self.version} placed in {len(self.updated)} profile(s):"]
        lines += [f"  {path}" for path in self.updated]
        lines.append(
            "Thunderbird started again." if self.restarted else "Start Thunderbird to load it."
        )
        return lines


def update_addon(
    bridge_dir: Path,
    *,
    home: Path,
    desktop: Desktop,
    restart: bool,
    build: Callable[[Path], Path] = build_package,
    sleep: Callable[[float], None] = time.sleep,
    run_dir: Path | None = None,
    now: Callable[[], datetime] = _CLOCK.now,
) -> UpdateReport:
    """Build the package and replace the installed add-on file in every profile that has it."""
    targets = [p / "extensions" / f"{EXTENSION_ID}.xpi" for p in profiles(home)]
    targets = [t for t in targets if t.is_file()]
    package = build(bridge_dir)
    report = UpdateReport(version=addon_version())
    if not targets:
        return report
    was_running = desktop.running()
    if was_running:
        if not restart:
            raise ChamberlainError(
                ErrorCode.SOURCE_BUSY,
                "Thunderbird is running: the add-on file can be replaced only while it is closed.",
                fix="Quit Thunderbird, or pass --restart to have it closed and started again.",
            )
        if not close_and_wait(desktop, sleep=sleep):
            raise ChamberlainError(
                ErrorCode.SOURCE_BUSY,
                "Thunderbird did not close within a minute; nothing was replaced.",
                fix="Answer any question Thunderbird is showing, quit it, and run this again.",
            )
    if run_dir is not None:
        # Thunderbird stays closed while the file is replaced; the tick must not start it.
        mark_closed(run_dir, now())
    data = package.read_bytes()
    for target in targets:
        staging = target.with_suffix(".xpi.new")
        staging.write_bytes(data)
        staging.replace(target)
        report.updated.append(target)
    if restart and was_running:
        desktop.start()
        report.restarted = True
    if run_dir is not None and report.restarted:
        clear_closed(run_dir)
    return report


class SystemDesktop:
    """Thunderbird on this computer, through the operating system's own tools."""

    def __init__(self, bridge_dir: Path | None = None) -> None:
        self._executable: str | None = None
        self._bridge_dir = bridge_dir

    def _quit_through_addon(self) -> bool:
        """File > Quit through the add-on: in the tray, closing a window only hides it."""
        if self._bridge_dir is None:
            return False
        try:
            BridgeClient(RuntimeConnector(self._bridge_dir)).call(Command.QUIT, StatusArgs())
        except ChamberlainError:
            return False
        return True

    def running(self) -> bool:
        if sys.platform == "win32":
            done = _run(["tasklist", "/FI", "IMAGENAME eq thunderbird.exe", "/FO", "CSV", "/NH"])
            return "thunderbird.exe" in done.lower()
        return _run(["pgrep", "-x", "thunderbird"]).strip() != ""

    def close(self) -> None:
        if self._quit_through_addon():
            return
        if sys.platform == "win32":
            self._executable = (
                _run(_powershell("(Get-Process thunderbird | Select-Object -First 1).Path")).strip()
                or None
            )
            _run(
                _powershell(
                    "Get-Process thunderbird | ForEach-Object { [void]$_.CloseMainWindow() }"
                )
            )
        elif sys.platform == "darwin":
            _run(["osascript", "-e", 'quit app "Thunderbird"'])
        else:
            _run(["pkill", "-TERM", "-x", "thunderbird"])

    def _windows_executable(self) -> str:
        if self._executable:
            return self._executable
        for variable in ("ProgramFiles", "ProgramFiles(x86)"):
            base = os.environ.get(variable)
            if base and (found := Path(base) / "Mozilla Thunderbird" / "thunderbird.exe").is_file():
                return str(found)
        return shutil.which("thunderbird") or str(
            Path(r"C:\Program Files\Mozilla Thunderbird") / "thunderbird.exe"
        )

    def start(self) -> None:
        if sys.platform == "win32":
            ensure_tray(thunderbird_home())
            subprocess.Popen([self._windows_executable()], close_fds=True)
        elif sys.platform == "darwin":
            subprocess.Popen(["open", "-a", "Thunderbird"])
        else:
            subprocess.Popen(["thunderbird"])


def _powershell(command: str) -> Sequence[str]:
    return ["powershell", "-NoProfile", "-NonInteractive", "-Command", command]


def _run(args: Sequence[str]) -> str:
    done = subprocess.run(list(args), capture_output=True, text=True, check=False)
    return done.stdout


__all__ = [
    "Desktop",
    "SystemDesktop",
    "UpdateReport",
    "clear_closed",
    "close_and_wait",
    "closed_on_purpose",
    "control",
    "ensure_tray",
    "mark_closed",
    "profiles",
    "thunderbird_home",
    "update_addon",
]
