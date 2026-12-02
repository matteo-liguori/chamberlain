"""`recipients`: learn known recipients from each mail source's Sent folder."""

import argparse
from contextlib import closing
from pathlib import Path
from typing import TextIO

from chamberlain.connections import open_app
from chamberlain.schema.errors import ChamberlainError, ErrorCode
from chamberlain.surface.commands.base import (
    EXIT_FAILED,
    EXIT_OK,
    Command,
    print_json,
    rooted,
)
from chamberlain.writes.seed import DEFAULT_MONTHS, seed_all


def _arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("action", choices=["seed"])
    parser.add_argument(
        "--months", type=int, default=DEFAULT_MONTHS, help="how far back to read (default 24)"
    )


@rooted()
def _recipients(root: Path, args: argparse.Namespace, out: TextIO) -> int:
    """Read each mail source's Sent folder and record its recipients as known (G-15)."""
    if not 1 <= args.months <= 120:
        raise ChamberlainError(
            ErrorCode.REQUEST_INVALID, "--months is between 1 and 120.", field="months"
        )
    with closing(open_app(root)) as app:
        reports = seed_all(
            app.context.db,
            dict(app.context.sources.mail),
            app.context.clock,
            months=args.months,
        )
    print_json(out, {"sources": [r.summary() for r in reports], "months": args.months})
    return EXIT_OK if reports and all(r.complete for r in reports) else EXIT_FAILED


RECIPIENTS = Command(
    "recipients",
    "known recipients: seed them from each mail source's Sent folder",
    _recipients,
    _arguments,
    blocked_in_rehearsal=True,
)
