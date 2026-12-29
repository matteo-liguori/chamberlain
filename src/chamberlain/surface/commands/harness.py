"""`tick`: run one tick of the harness."""

import argparse
import io
from contextlib import closing
from pathlib import Path
from typing import Any, TextIO

from chamberlain.connections.desktop import ensure_thunderbird
from chamberlain.connections.load import load_connections
from chamberlain.runs.plan import due_passes
from chamberlain.surface.agent import dispatch
from chamberlain.surface.agent.runtime import archive_expired
from chamberlain.surface.commands.base import Command, print_json, rooted
from chamberlain.surface.viewer.presence import ensure_viewer
from chamberlain.wiring.app import run_tick
from chamberlain.wiring.startup import open_app


def _tick_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--quiet", action="store_true", help="print nothing (for pythonw, which has no console)"
    )


@rooted()
def _run_tick(root: Path, args: argparse.Namespace, out: TextIO) -> int:
    with closing(open_app(root)) as app:
        ensure_thunderbird(root)
        if load_connections(root).viewer.open_on_start:
            ensure_viewer(root)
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


TICK = Command(
    "tick",
    "run one tick (exit status 10: events wait and no session is active)",
    _tick,
    _tick_arguments,
)
