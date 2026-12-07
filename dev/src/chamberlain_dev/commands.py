"""The commands this package adds to `chamberlain`, found through its entry point.

Kept light: each handler imports its machinery only when it runs, so every `chamberlain`
command pays nothing for them.
"""

import argparse
from pathlib import Path
from typing import TextIO

from chamberlain.surface.commands.base import EXIT_OK, Command, print_json, rooted
from chamberlain_dev.agentview.commands import COMMANDS as AGENT_VIEW
from chamberlain_dev.importer.commands import CARDS, IMPORT, MIGRATE
from chamberlain_dev.livetest.model import DEFAULT_WORKERS
from chamberlain_dev.scenarios.commands import COMMANDS as SCENARIOS


def _live_test_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "action", nargs="?", choices=["run", "grant", "sweep", "report"], default="run"
    )
    parser.add_argument("--only", action="append", default=[], help="only scenarios matching this")
    parser.add_argument("--skip", action="append", default=[], help="leave out scenarios matching")
    parser.add_argument("--keep", action="store_true", help="leave the test items in place")
    parser.add_argument(
        "--retry",
        dest="retry_from",
        metavar="RUN",
        help="run again only what failed or never ran in RUN (a run id, or latest)",
    )
    parser.add_argument("--dry-run", action="store_true", help="show the plan and touch nothing")
    parser.add_argument(
        "--workers",
        type=int,
        default=DEFAULT_WORKERS,
        help=f"scenarios run side by side (default {DEFAULT_WORKERS}; 1 runs them one by one)",
    )
    parser.add_argument(
        "--approve-calendar-edits",
        action="store_true",
        help="for this run, approve changing and deleting the calendar events it makes",
    )
    parser.add_argument("--json", action="store_true", dest="as_json", help="also print the report")
    parser.add_argument("--run", dest="report_run", help="report: the run id (default: the latest)")


@rooted()
def _live_test(root: Path, args: argparse.Namespace, out: TextIO) -> int:
    from chamberlain_dev.livetest.commands import main
    from chamberlain_dev.livetest.runner import RunOptions

    options = RunOptions(
        only=tuple(args.only),
        skip=tuple(args.skip),
        keep=args.keep,
        dry_run=args.dry_run,
        approve_calendar_edits=args.approve_calendar_edits,
        retry_from=args.retry_from,
        workers=max(1, args.workers),
    )
    return main(args.action, root, options, out, as_json=args.as_json, run_id=args.report_run)


def _add_test_calendar_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("source", help="configured calendar source ID, such as calendar:work")


@rooted()
def _add_test_calendar(root: Path, args: argparse.Namespace, out: TextIO) -> int:
    from chamberlain_dev.livetest.config import add_test_calendar

    changed = add_test_calendar(root, args.source)
    print_json(out, {"ok": True, "source": args.source, "changed": changed})
    return EXIT_OK


COMMANDS: tuple[Command, ...] = (
    Command(
        "live-test",
        "exercise the harness against the real accounts (docs/live-test.md)",
        _live_test,
        _live_test_arguments,
        blocked_in_rehearsal=True,
    ),
    Command(
        "add-test-calendar",
        "enroll an existing calendar for live tests",
        _add_test_calendar,
        _add_test_calendar_arguments,
        blocked_in_rehearsal=True,
    ),
    IMPORT,
    CARDS,
    MIGRATE,
    *AGENT_VIEW,
    *SCENARIOS,
)
