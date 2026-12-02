"""`viewer`: serve the local viewer on 127.0.0.1 (G-18)."""

import argparse
import os
import webbrowser
from pathlib import Path
from typing import TextIO

from chamberlain.dataroot import rehearsal_info
from chamberlain.surface.commands.base import EXIT_OK, Command, rooted
from chamberlain.surface.viewer import presence as viewer_presence
from chamberlain.surface.viewer.server import launch
from chamberlain.writes.confirm import TOKEN_FILE

CLAUDE_CODE_ENV = "CLAUDECODE"
"""Set to 1 by Claude Code in the shells it starts."""


def _arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--port", type=int, default=0, help="port (default: a random free one)")
    parser.add_argument("--no-open", action="store_true", help="do not open the browser")
    parser.add_argument(
        "--print-url",
        action="store_true",
        help="do not open the system browser; print a ready-to-open address (the default under "
        "Claude Code, so the Claude app's built-in browser pane can open it)",
    )
    parser.add_argument(
        "--browser",
        action="store_true",
        help="open the system browser even under Claude Code",
    )
    parser.add_argument("--resume-token", action="store_true", help=argparse.SUPPRESS)


@rooted()
def _viewer(root: Path, args: argparse.Namespace, out: TextIO) -> int:
    """Serve the viewer. The token goes to the browser only, never to this output (G-18)."""
    print_url = args.print_url or (
        os.environ.get(CLAUDE_CODE_ENV) == "1" and not args.browser and not args.no_open
    )
    running = None if args.resume_token else viewer_presence.running_url(root)
    if running is not None and args.port == 0:
        # One viewer per data root: show the running one instead of starting a second.
        if print_url:
            out.write(f"Viewer (already running): {running}\n")
        elif not args.no_open:
            if viewer_presence.page_alive(root):
                out.write("The viewer is already running and its window is open.\n")
            else:
                opener = viewer_presence.window_opener(root)
                if rehearsal_info(root) is not None:
                    token = (root / "run" / TOKEN_FILE).read_text(encoding="utf-8").strip()
                    webbrowser.open(f"{running}#token={token}")
                else:
                    opener(running)
                out.write("The viewer is already running; it has been opened in the browser.\n")
        else:
            out.write("The viewer is already running.\n")
        return EXIT_OK
    viewer = launch(
        root,
        port=args.port,
        open_browser=not (args.no_open or print_url),
        print_url=print_url,
        out=out,
        resume=args.resume_token,
        restarts_itself=True,
    )
    try:
        viewer.serve_forever()
    except KeyboardInterrupt:
        out.write("Viewer stopped." + chr(10))
    finally:
        viewer.close()
    return EXIT_OK


VIEWER = Command(
    "viewer",
    "serve the local viewer on 127.0.0.1 and open it in the browser",
    _viewer,
    _arguments,
)
