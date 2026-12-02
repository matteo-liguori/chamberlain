"""`cleanup`: move old mail to Trash by the cleanup rules (docs/cleanup.md)."""

import argparse
from contextlib import closing
from pathlib import Path
from typing import TextIO

from chamberlain.cleanup.rules import only_source
from chamberlain.cleanup.run import propose_grants, run_cleanup
from chamberlain.connections import load_connections, open_app
from chamberlain.schema.errors import ChamberlainError
from chamberlain.surface.commands.base import (
    EXIT_FAILED,
    EXIT_OK,
    Command,
    plain_fail,
    rooted,
)


def _arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("action", choices=["plan", "grant", "run"])
    parser.add_argument("--source", help="apply the configured rules only to this mailbox")


@rooted(plain=True)
def _cleanup(root: Path, args: argparse.Namespace, out: TextIO) -> int:
    """`plan` counts, `grant` proposes the owner's grant, `run` moves to Trash (docs/cleanup.md)."""
    try:
        connections = load_connections(root)
        config = connections.cleanup
        if args.source:
            source = connections.sources.get(args.source)
            if not args.source.startswith("mail:") or source is None or not source.enabled:
                out.write("Choose a configured, enabled mailbox.\n")
                return EXIT_FAILED
            config = only_source(config, args.source)
        if not config.rules:
            if args.source:
                out.write(f"No cleanup rules apply to {args.source}.\n")
            else:
                out.write("No cleanup rules in connections.yaml (see docs/cleanup.md).\n")
            return EXIT_OK
        with closing(open_app(root)) as app:
            if args.action == "grant":
                for source, state, handle in propose_grants(app.context, config):
                    out.write(f"{source}: {state} {handle}\n")
                out.write("Confirm each waiting grant in the viewer (chamberlain viewer).\n")
                return EXIT_OK
            report = run_cleanup(app.context, config, dry_run=args.action == "plan")
    except ChamberlainError as error:
        return plain_fail(out, error)
    out.write("\n".join(report.lines(dry_run=args.action == "plan")) + "\n")
    return EXIT_FAILED if report.failed else EXIT_OK


CLEANUP = Command(
    "cleanup",
    "move old mail to Trash by the cleanup rules (plan, grant or run)",
    _cleanup,
    _arguments,
)
