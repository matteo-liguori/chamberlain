"""`tick`, `rehearsal` and `live-test`: run the harness, on a copy or on the real accounts."""

import argparse
import io
from contextlib import closing
from pathlib import Path
from typing import Any, TextIO

from chamberlain.app.wiring import run_tick
from chamberlain.connections import open_app
from chamberlain.connections.desktop import ensure_thunderbird
from chamberlain.livetest.commands import main as live_test_main
from chamberlain.livetest.runner import DEFAULT_WORKERS, RunOptions
from chamberlain.runs.notifications import notify_owner_passes
from chamberlain.runs.plan import due_passes
from chamberlain.surface import rehearsal
from chamberlain.surface.agent import dispatch
from chamberlain.surface.agent.runtime import archive_expired
from chamberlain.surface.commands.base import Command, print_json, rooted
from chamberlain.writes.held import count_standalone_for_pass


def _tick_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--quiet", action="store_true", help="print nothing (for pythonw, which has no console)"
    )


@rooted()
def _run_tick(root: Path, args: argparse.Namespace, out: TextIO) -> int:
    with closing(open_app(root)) as app:
        ensure_thunderbird(root, rehearsal=app.context.rehearsal)
        ran, wake = run_tick(app)
        if ran:
            archive_expired(app.context)
            notify_owner_passes(app.context, standalone_asks=count_standalone_for_pass)
        dispatched = dispatch.tick(app.context)
        due = due_passes(app.context)
    result: dict[str, Any] = {"ran": ran, "wake": wake != 0, "due": due}
    if dispatched is not None:
        result["dispatch"] = dispatched
    print_json(out, result)
    return wake


def _tick(args: argparse.Namespace, out: TextIO) -> int:
    """Run one tick; `--quiet` discards all output, errors included."""
    return _run_tick(args, io.StringIO() if args.quiet else out)


def _rehearsal_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("action", choices=["start", "run", "summary", "reset"])
    parser.add_argument("--pass", dest="selection", help="run: enabled schedule name")
    parser.add_argument("--model", default=rehearsal.DEFAULT_MODEL, help="run: Codex model")
    parser.add_argument("--effort", default=rehearsal.DEFAULT_EFFORT, help="run: reasoning effort")


@rooted()
def _rehearsal(root: Path, args: argparse.Namespace, out: TextIO) -> int:
    return rehearsal.operate(
        root, args.action, out, selection=args.selection, model=args.model, effort=args.effort
    )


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
    options = RunOptions(
        only=tuple(args.only),
        skip=tuple(args.skip),
        keep=args.keep,
        dry_run=args.dry_run,
        approve_calendar_edits=args.approve_calendar_edits,
        retry_from=args.retry_from,
        workers=max(1, args.workers),
    )
    return live_test_main(
        args.action, root, options, out, as_json=args.as_json, run_id=args.report_run
    )


TICK = Command(
    "tick",
    "run one tick (exit status 10: events wait and no session is active)",
    _tick,
    _tick_arguments,
)

REHEARSAL = Command(
    "rehearsal",
    "work a pass on a private copy",
    _rehearsal,
    _rehearsal_arguments,
)

LIVE_TEST = Command(
    "live-test",
    "exercise the harness against the real accounts (docs/live-test.md)",
    _live_test,
    _live_test_arguments,
    blocked_in_rehearsal=True,
)
