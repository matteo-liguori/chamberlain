"""What everything that starts a child process shares: creation flags and our own command."""

import subprocess
import sys
from pathlib import Path

NO_WINDOW: int = getattr(subprocess, "CREATE_NO_WINDOW", 0)
"""`creationflags` that keep a console window from flashing up on Windows; 0 elsewhere."""


def windowless_python(python: Path | None = None) -> Path:
    """`pythonw.exe` beside the interpreter on Windows, so no console window appears."""
    exe = python or Path(sys.executable)
    quiet = exe.with_name("pythonw.exe")
    return quiet if sys.platform == "win32" and quiet.is_file() else exe


def powershell(command: str) -> list[str]:
    """The command line that runs one PowerShell command without a profile or a prompt."""
    return ["powershell", "-NoProfile", "-NonInteractive", "-Command", command]


def cli_arguments(data_root: Path) -> list[str]:
    """What follows the interpreter to run a command of this program on a data root."""
    return ["-m", "chamberlain.surface.cli", "--data", str(data_root)]
