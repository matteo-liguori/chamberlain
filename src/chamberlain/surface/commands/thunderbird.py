"""`thunderbird` and `addon`: look after the desktop mail client the harness reads through."""

import argparse
from pathlib import Path
from typing import TextIO

from chamberlain.connectors.thunderbird.update import (
    SystemDesktop,
    control,
    thunderbird_home,
    update_addon,
)
from chamberlain.schema.errors import ChamberlainError
from chamberlain.surface.commands.base import EXIT_OK, Command, plain_fail, rooted
from chamberlain.surface.runner import data_root


def _thunderbird_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("action", choices=["close", "start", "status"])


def _thunderbird(args: argparse.Namespace, out: TextIO) -> int:
    try:
        base: Path | None = data_root(args.data)
    except ChamberlainError:
        base = None  # no data root yet (setup): closing falls back to the window
    bridge = None if base is None else base / "bridge"
    status, line = control(
        args.action, SystemDesktop(bridge), run_dir=None if base is None else base / "run"
    )
    out.write(line + "\n")
    return status


def _addon_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("action", choices=["update"])
    parser.add_argument(
        "--restart",
        action="store_true",
        help="close Thunderbird normally first and start it again after",
    )


@rooted(plain=True)
def _addon(root: Path, args: argparse.Namespace, out: TextIO) -> int:
    """Build the add-on and put it in place of the installed file in every Thunderbird profile."""
    try:
        report = update_addon(
            root / "bridge",
            home=thunderbird_home(),
            desktop=SystemDesktop(root / "bridge"),
            restart=args.restart,
            run_dir=root / "run",
        )
    except ChamberlainError as error:
        return plain_fail(out, error)
    out.write("\n".join(report.lines()) + "\n")
    return EXIT_OK


THUNDERBIRD = Command(
    "thunderbird",
    "close, start or check Thunderbird",
    _thunderbird,
    _thunderbird_arguments,
    blocked_in_rehearsal=True,
)

ADDON = Command(
    "addon",
    "update the Thunderbird add-on by replacing its file in the profile (not the UI)",
    _addon,
    _addon_arguments,
    blocked_in_rehearsal=True,
)
