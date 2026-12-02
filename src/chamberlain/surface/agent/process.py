"""A quiet status probe shared by the agents' sign-in checks."""

import subprocess
from collections.abc import Mapping

from chamberlain.procflags import NO_WINDOW


def run_quiet(
    args: list[str], *, timeout: float, env: Mapping[str, str] | None = None
) -> "subprocess.CompletedProcess[str] | None":
    """Run a status command without a window or a terminal and return its output, or None when it
    could not be run or did not finish in time: a probe that fails is not an answer."""
    try:
        return subprocess.run(
            args,
            env=env,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            check=False,
            creationflags=NO_WINDOW,
        )
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return None
