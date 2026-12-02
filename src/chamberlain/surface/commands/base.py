"""What a command is, and what every command handler shares.

Contract: docs/contracts/02-tools.md (T-14, T-16). A command is declared once, as a `Command`:
its name and help, how it adds its arguments, its handler, and its rehearsal rule. `cli.py`
builds the parser and dispatches from those declarations and holds no command logic.
"""

import argparse
import functools
import json
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, TextIO

from chamberlain.schema.envelope import error_reply
from chamberlain.schema.errors import ChamberlainError
from chamberlain.surface.runner import DATA_ENV, data_root

EXIT_OK = 0
EXIT_FAILED = 1
EXIT_INVALID = 2
EXIT_UNCERTAIN = 3

Handler = Callable[[argparse.Namespace, TextIO], int]
"""What `main` calls: parsed arguments and the output stream; returns the exit code."""

RootedHandler = Callable[[Path, argparse.Namespace, TextIO], int]
"""A handler that works inside a data root, wrapped by `rooted`."""


def no_arguments(parser: argparse.ArgumentParser) -> None:
    """For a command that takes nothing."""


def never(args: argparse.Namespace) -> bool:
    return False


@dataclass(frozen=True)
class Command:
    """One command line command: everything `cli.py` needs to parse, guard and run it."""

    name: str
    help: str
    run: Handler
    add_arguments: Callable[[argparse.ArgumentParser], None] = no_arguments
    checks_data_root: bool = True
    """False for commands that never touch a data root (they run before the data-root checks)."""
    blocked_in_rehearsal: bool = False
    """An operator command: refused while the data root is a rehearsal copy (T-14)."""
    rehearsal_exempt: Callable[[argparse.Namespace], bool] = never
    """Arguments that stay allowed in rehearsal although the command is blocked."""


def print_json(out: TextIO, value: Any) -> None:
    out.write(json.dumps(value, indent=2, ensure_ascii=False) + "\n")


def fail(out: TextIO, error: ChamberlainError) -> int:
    """A failure as a JSON error envelope, for commands an agent drives."""
    print_json(out, error_reply(error).model_dump(mode="json", exclude_none=True))
    return EXIT_FAILED


def plain_fail(out: TextIO, error: ChamberlainError) -> int:
    """A failure as one line of text, for commands the owner types."""
    out.write(f"{error.message} {error.fix}".rstrip() + "\n")
    return EXIT_FAILED


def rooted(
    *, plain: bool = False, missing: int = EXIT_FAILED
) -> Callable[[RootedHandler], Handler]:
    """Resolve the data root once; no root exits `missing` (T-14), a raised error is JSON."""

    def wrap(run: RootedHandler) -> Handler:
        @functools.wraps(run)
        def command(args: argparse.Namespace, out: TextIO) -> int:
            try:
                root = data_root(args.data)
            except ChamberlainError as error:
                if plain:
                    out.write(f"Set {DATA_ENV} or pass --data before the command.\n")
                else:
                    fail(out, error)
                return missing
            try:
                return run(root, args, out)
            except ChamberlainError as error:
                return fail(out, error)

        return command

    return wrap
