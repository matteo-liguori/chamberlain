"""`import`, `cards` and `migrate`: bring the v1 installation's data across."""

import argparse
from dataclasses import asdict
from pathlib import Path
from typing import TextIO

from chamberlain.connectors.caldav.setup import verify as icloud_verify
from chamberlain.ports.clock import SystemClock
from chamberlain.surface.commands.base import EXIT_OK, Command, print_json, rooted


def _parser_options(step: argparse.ArgumentParser, name: str) -> None:
    step.add_argument("old_root", type=Path, help="v1 data folder")
    if name in {"detect", "prepare", "switch", "archive"}:
        step.add_argument(
            "--old-checkout", type=Path, help="v1 source folder (default: found next to OLD_ROOT)"
        )
    if name in {"verify", "switch"}:
        step.add_argument("--report-snapshot", type=Path, help="optional offline comparison")
    if name in {"switch", "archive"}:
        step.add_argument("--apply", action="store_true", help="act; without it only show the plan")
    if name == "switch":
        targets = step.add_mutually_exclusive_group(required=False)
        targets.add_argument("--old-task", help="full name of the installed v1 scheduled task")
        targets.add_argument("--sandbox-manifest", type=Path, help="isolated rehearsal schedule")
        step.add_argument("--expected-sha256")
        step.add_argument("--new-task")
        step.add_argument("--old-command")
        step.add_argument("--new-command")
        step.add_argument("--old-arguments", default="")
        step.add_argument("--new-arguments", default="")
        step.add_argument(
            "--pause-app-automations",
            action="store_true",
            help="pause the agent-app automations that run v1 (Codex: status PAUSED)",
        )
        step.add_argument(
            "--keep-v1-addon",
            action="store_true",
            help="do not archive v1's Thunderbird add-on and native host",
        )
    if name == "archive":
        step.add_argument("--keep-days", type=int, help="days to keep the archive (default: 30)")
        step.add_argument("--also", type=Path, nargs="*", default=[], help="more folders to move")
        step.add_argument(
            "--in-use", type=Path, nargs="*", default=[], help="folders to move later, not now"
        )
        step.add_argument(
            "--confirm-switched",
            action="store_true",
            help="archive although the migration did not record a switch (switched by hand)",
        )


def migration_parser(parser: argparse.ArgumentParser) -> None:
    steps = parser.add_subparsers(dest="action", required=True)
    for name in ("detect", "status", "prepare", "verify", "switch", "grants", "archive"):
        _parser_options(steps.add_parser(name), name)


def _migrate(args: argparse.Namespace, out: TextIO) -> int:
    from chamberlain_dev.importer.migration import migration_command  # the importer loads here only

    return migration_command(args, out)


def _import_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("old_root", help="the old data root (use a copy)")


@rooted()
def _import(root: Path, args: argparse.Namespace, out: TextIO) -> int:
    from chamberlain_dev.importer.run import run_import  # the importer loads here only

    print_json(out, run_import(Path(args.old_root), root, caldav_check=icloud_verify).summary())
    return EXIT_OK


def _cards_arguments(parser: argparse.ArgumentParser) -> None:
    actions = parser.add_subparsers(dest="action", required=True)
    seed = actions.add_parser("seed-recognise", help="backfill hints from archived v1 cases")
    seed.add_argument("--from-v1", required=True, type=Path, help="archived v1 monitor.db")
    seed.add_argument("--apply", action="store_true", help="write (default: preview)")


@rooted()
def _cards(root: Path, args: argparse.Namespace, out: TextIO) -> int:
    from chamberlain_dev.importer.seed_recognise import seed_recognise  # loads here only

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
    _migrate,
    migration_parser,
    blocked_in_rehearsal=True,
)
