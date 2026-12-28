"""`requests`: the bug reports and feature requests the assistant saved, for the development agent.
Without this package the viewer puts each before the owner to submit (`requests_api.py`)."""

import argparse
from pathlib import Path
from typing import TextIO

from chamberlain.memory import feedback
from chamberlain.schema.errors import ChamberlainError
from chamberlain.surface.commands.base import EXIT_OK, Command, plain_fail, rooted


def _arguments(parser: argparse.ArgumentParser) -> None:
    actions = parser.add_subparsers(dest="action")
    actions.add_parser("show", help="print one request").add_argument("id")
    actions.add_parser("done", help="move a request to done").add_argument("id")


@rooted(plain=True)
def _requests(root: Path, args: argparse.Namespace, out: TextIO) -> int:
    try:
        if args.action == "show":
            out.write(feedback.locate(root, args.id).read_text(encoding="utf-8"))
        elif args.action == "done":
            out.write(f"Done: {feedback.finish(root, args.id)}\n")
        else:
            entries = feedback.open_requests(root)
            for entry in entries:
                out.write(f"{entry.date} | {entry.id} | {entry.title} | {entry.path}\n")
            if not entries:
                out.write("No open requests.\n")
    except ChamberlainError as error:
        return plain_fail(out, error)
    return EXIT_OK


REQUESTS = Command(
    "requests",
    "bug reports and feature requests about Chamberlain",
    _requests,
    _arguments,
)
