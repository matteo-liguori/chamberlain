"""`tick` and `rehearsal`: run the harness, on the real accounts or on a copy."""

import argparse
import io
from contextlib import closing
from pathlib import Path
from typing import Any, TextIO

from chamberlain.app.wiring import run_tick
from chamberlain.connections import open_app
from chamberlain.connections.desktop import ensure_thunderbird
from chamberlain.runs.plan import due_passes
from chamberlain.surface import rehearsal
from chamberlain.surface.agent import dispatch
from chamberlain.surface.agent.runtime import archive_expired
from chamberlain.surface.commands.base import Command, print_json, rooted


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
