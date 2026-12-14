"""The Chamberlain MCP server over a scenario's fake world: `python -m ….server --data ROOT`.

The core's own server opens the app from the profile, which would build the real connectors;
this one opens it over the stored fake world, one app per call, as the core's does.
"""

import argparse
import sys
from collections.abc import Mapping, Sequence
from io import TextIOWrapper
from pathlib import Path
from typing import Any

from chamberlain.dataroot import refuse_inside_checkout
from chamberlain.schema.base import Model
from chamberlain.schema.envelope import Reply, error_reply
from chamberlain.schema.errors import ChamberlainError
from chamberlain.surface.mcp_server import serve
from chamberlain.wiring.startup import open_app
from chamberlain_dev.scenarios.world import router


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="chamberlain-scenario-server")
    parser.add_argument("--data", required=True)
    root = Path(parser.parse_args(argv).data)
    refuse_inside_checkout(str(root))

    def call_tool(name: str, arguments: Mapping[str, Any]) -> Reply[Model]:
        try:
            app = open_app(root, sources=router(root))
        except ChamberlainError as error:
            return error_reply(error)
        try:
            return app.call(name, arguments)
        finally:
            app.close()

    for stream in (sys.stdin, sys.stdout):
        if isinstance(stream, TextIOWrapper):
            stream.reconfigure(encoding="utf-8")
    return serve(sys.stdin, sys.stdout, call_tool) or 0


if __name__ == "__main__":
    raise SystemExit(main())
