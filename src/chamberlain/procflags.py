"""What everything that starts a child process shares: creation flags and our own command."""

import subprocess
from pathlib import Path

NO_WINDOW: int = getattr(subprocess, "CREATE_NO_WINDOW", 0)
"""`creationflags` that keep a console window from flashing up on Windows; 0 elsewhere."""


def cli_arguments(data_root: Path) -> list[str]:
    """What follows the interpreter to run a command of this program on a data root."""
    return ["-m", "chamberlain.surface.cli", "--data", str(data_root)]
