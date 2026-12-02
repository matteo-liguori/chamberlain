"""`schedule`: the hidden operating system tick, and the agent automation text."""

import argparse
from pathlib import Path
from typing import TextIO

from chamberlain.schema.errors import ChamberlainError
from chamberlain.surface.commands.base import EXIT_OK, Command, plain_fail, rooted
from chamberlain.surface.schedule_install import (
    automation_prompts,
    default_target,
    install,
    uninstall,
)


def _arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("action", choices=["install", "uninstall", "prompts"])
    parser.add_argument("--apply", action="store_true", help="do it (default: show the plan)")
    parser.add_argument(
        "--every-minutes",
        type=int,
        default=None,
        help="tick interval in minutes (default: the profile's tick.every_minutes, 60)",
    )


@rooted(plain=True)
def _schedule(root: Path, args: argparse.Namespace, out: TextIO) -> int:
    try:
        if args.action == "prompts":
            lines = automation_prompts(root)
        elif args.action == "install":
            lines = install(
                default_target(root), every_minutes=args.every_minutes, apply=args.apply
            )
        else:
            lines = uninstall(default_target(root), apply=args.apply)
    except ChamberlainError as error:
        return plain_fail(out, error)
    out.write(("\n\n" if args.action == "prompts" else "\n").join(lines) + "\n")
    return EXIT_OK


SCHEDULE = Command(
    "schedule",
    "install the operating system tick, or print the agent automations",
    _schedule,
    _arguments,
    blocked_in_rehearsal=True,
)
