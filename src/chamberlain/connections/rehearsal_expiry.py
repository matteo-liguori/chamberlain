"""Windows Task Scheduler deletes a rehearsal generation once its lifetime ends."""

import re
import subprocess
import sys
from contextlib import suppress
from datetime import timedelta
from pathlib import Path
from xml.sax.saxutils import escape

from chamberlain.dataroot import RehearsalInfo
from chamberlain.domain.timefmt import ts
from chamberlain.schema.errors import ChamberlainError, ErrorCode


def _task_name(generation: str) -> str:
    if not re.fullmatch(r"[0-9a-f]{32}", generation):
        raise ValueError("Invalid rehearsal generation")
    return f"Chamberlain rehearsal expiry {generation}"


def _schtasks(*arguments: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["schtasks.exe", *arguments], capture_output=True, text=True, check=False)


def _task_python() -> Path:
    """The interpreter the live tick uses (`schedule_install.tick_python`): `pythonw` if present."""
    executable = Path(sys.executable)
    windowless = executable.with_name("pythonw.exe")
    return windowless if windowless.is_file() else executable


def schedule_expiry(root: Path, info: RehearsalInfo) -> None:
    """Install one local task, with retries for open Windows file handles."""
    if sys.platform != "win32":
        return
    definition = root / "rehearsal-task.xml"
    definition.write_bytes(task_xml(root, info, _task_python()).encode("utf-16"))
    try:
        result = _schtasks("/Create", "/TN", _task_name(info.id), "/XML", str(definition))
    finally:
        definition.unlink(missing_ok=True)
    if result.returncode:
        raise ChamberlainError(
            ErrorCode.CONFIG_INVALID,
            "Windows Task Scheduler could not register rehearsal expiry.",
            detail=(result.stderr or result.stdout)[:300],
        )


def cancel_expiry(generation: str) -> None:
    """A reset removes its task early. A task already gone needs no cleanup."""
    if sys.platform == "win32":
        with suppress(OSError):
            _schtasks("/Delete", "/TN", _task_name(generation), "/F")


def task_xml(root: Path, info: RehearsalInfo, python: Path) -> str:
    """A logged-on-user task with missed-run recovery and a bounded retry window.

    It runs the installed package with the interpreter the live tick uses, never a path into the
    checkout that started it, so a merged or deleted worktree cannot break it."""
    arguments = subprocess.list2cmdline(
        ["-E", "-m", "chamberlain.connections.rehearsal", str(root), info.id]
    )
    return f"""<?xml version="1.0" encoding="UTF-16"?>
<Task version="1.2" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">
  <Triggers>
    <TimeTrigger>
      <StartBoundary>{ts(info.expires_at)}</StartBoundary>
      <EndBoundary>{ts(info.expires_at + timedelta(days=14))}</EndBoundary>
      <Enabled>true</Enabled>
    </TimeTrigger>
  </Triggers>
  <Principals>
    <Principal id="Author">
      <LogonType>InteractiveToken</LogonType>
      <RunLevel>LeastPrivilege</RunLevel>
    </Principal>
  </Principals>
  <Settings>
    <MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>
    <DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>
    <StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>
    <StartWhenAvailable>true</StartWhenAvailable>
    <Hidden>true</Hidden>
    <ExecutionTimeLimit>PT10M</ExecutionTimeLimit>
    <DeleteExpiredTaskAfter>PT1H</DeleteExpiredTaskAfter>
    <RestartOnFailure>
      <Interval>PT15M</Interval>
      <Count>96</Count>
    </RestartOnFailure>
  </Settings>
  <Actions Context="Author">
    <Exec>
      <Command>{escape(str(python))}</Command>
      <Arguments>{escape(arguments)}</Arguments>
    </Exec>
  </Actions>
</Task>
"""
