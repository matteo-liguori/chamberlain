"""The command line: an index of the commands, over `App.call`.

Contract: docs/contracts/02-tools.md (T-14, T-16). No business logic here: each command is
declared once as a `Command` in `surface/commands/`, and this module builds the parser from
that list, applies the data-root and rehearsal rules, and dispatches. `chamberlain --help`
lists the commands and what each is for.
"""

import argparse
import io
import os
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any, TextIO

from chamberlain import __version__
from chamberlain.dataroot import refuse_inside_checkout, rehearsal_info
from chamberlain.schema.errors import ChamberlainError, ErrorCode
from chamberlain.surface.commands import (
    cleanup,
    config,
    connection,
    dictation,
    export,
    facts,
    harness,
    recipients,
    schedule,
    thunderbird,
    tools,
    v1,
    viewer,
)
from chamberlain.surface.commands.base import EXIT_FAILED as EXIT_FAILED
from chamberlain.surface.commands.base import EXIT_INVALID as EXIT_INVALID
from chamberlain.surface.commands.base import EXIT_OK as EXIT_OK
from chamberlain.surface.commands.base import Command, fail
from chamberlain.surface.commands.viewer import CLAUDE_CODE_ENV as CLAUDE_CODE_ENV
from chamberlain.surface.runner import DATA_ENV

COMMANDS: tuple[Command, ...] = (
    tools.TOOLS_LIST,
    tools.SCHEMA,
    tools.PROMPT,
    connection.SETUP,
    connection.AGENT,
    config.CONFIG,
    connection.STATUS,
    config.UPDATES,
    v1.MIGRATE,
    cleanup.CLEANUP,
    export.EXPORT,
    thunderbird.ADDON,
    v1.IMPORT,
    v1.CARDS,
    facts.FACTS,
    dictation.DICTATION,
    recipients.RECIPIENTS,
    harness.LIVE_TEST,
    harness.TICK,
    thunderbird.THUNDERBIRD,
    schedule.SCHEDULE,
    harness.REHEARSAL,
    viewer.VIEWER,
    *tools.TOOL_COMMANDS,
)
_BY_NAME = {command.name: command for command in COMMANDS}


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="chamberlain", description="Chamberlain command line.")
    parser.add_argument("--version", action="version", version=f"chamberlain {__version__}")
    parser.add_argument("--data", help=f"data root (default: ${DATA_ENV})")
    subparsers = parser.add_subparsers(dest="command", required=True)
    for command in COMMANDS:
        command.add_arguments(subparsers.add_parser(command.name, help=command.help))
    return parser


def _check_data_root(command: Command, args: argparse.Namespace) -> None:
    """Refuse a data root inside the checkout, and operator commands on a rehearsal copy."""
    data = args.data or os.environ.get(DATA_ENV)
    if not data:
        return
    refuse_inside_checkout(data)
    if (
        command.blocked_in_rehearsal
        and not command.rehearsal_exempt(args)
        and rehearsal_info(Path(data)) is not None
    ):
        raise ChamberlainError(
            ErrorCode.REQUEST_INVALID, "This operator command is unavailable in rehearsal."
        )


def main(argv: Sequence[str] | None = None, out: TextIO | None = None) -> int:
    console: TextIO = sys.stdout if sys.stdout is not None else io.StringIO()  # pythonw: none
    reconfigure: Any = getattr(console, "reconfigure", None)
    if out is None and callable(reconfigure):
        # Windows consoles default to a legacy code page; mail subjects carry emoji.
        reconfigure(encoding="utf-8")
    stream: TextIO = out or console
    args = _parser().parse_args(argv)
    command = _BY_NAME[args.command]
    if command.checks_data_root:
        try:
            _check_data_root(command, args)
        except ChamberlainError as error:
            return fail(stream, error)
    return command.run(args, stream)


if __name__ == "__main__":
    raise SystemExit(main())
