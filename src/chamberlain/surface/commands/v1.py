"""`import`, `cards` and `migrate`: bring the v1 installation's data across."""

import argparse
from dataclasses import asdict
from pathlib import Path
from typing import TextIO

from chamberlain.connectors.caldav.setup import verify as icloud_verify
from chamberlain.importer.run import run_import
from chamberlain.importer.seed_recognise import seed_recognise
from chamberlain.ports.clock import SystemClock
from chamberlain.surface.commands.base import EXIT_OK, Command, print_json, rooted
from chamberlain.surface.migration import migration_command, migration_parser


def _import_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("old_root", help="the old data root (use a copy)")


@rooted()
def _import(root: Path, args: argparse.Namespace, out: TextIO) -> int:
    print_json(out, run_import(Path(args.old_root), root, caldav_check=icloud_verify).summary())
    return EXIT_OK


def _cards_arguments(parser: argparse.ArgumentParser) -> None:
    actions = parser.add_subparsers(dest="action", required=True)
    seed = actions.add_parser("seed-recognise", help="backfill hints from archived v1 cases")
    seed.add_argument("--from-v1", required=True, type=Path, help="archived v1 monitor.db")
    seed.add_argument("--apply", action="store_true", help="back up and write (default: preview)")


@rooted()
def _cards(root: Path, args: argparse.Namespace, out: TextIO) -> int:
    result = seed_recognise(root, args.from_v1, SystemClock(), apply=args.apply)
    print_json(out, {"dry_run": not args.apply, **asdict(result)})
    return EXIT_OK


IMPORT = Command(
    "import",
    "import the old harness's data (the old folder is only read)",
    _import,
    _import_arguments,
    blocked_in_rehearsal=True,
)

CARDS = Command(
    "cards",
    "maintain the local card store",
    _cards,
    _cards_arguments,
)

MIGRATE = Command(
    "migrate",
    "move a v1 installation to v2",
    migration_command,
    migration_parser,
    blocked_in_rehearsal=True,
)
