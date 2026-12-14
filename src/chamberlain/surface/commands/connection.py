"""`setup`, `agent` and `status`: which accounts, which agent app, what each source can do."""

import argparse
from contextlib import closing
from pathlib import Path
from typing import Any, TextIO

from chamberlain.agents import AGENT_NAMES, agent_model
from chamberlain.connections import load_connections
from chamberlain.connections.load import set_agent
from chamberlain.connections.setup import provider_setup
from chamberlain.ports.clock import SystemClock
from chamberlain.runs import dispatch as dispatch_policy
from chamberlain.schema.errors import ChamberlainError
from chamberlain.store.db import transaction
from chamberlain.surface.commands.base import (
    EXIT_INVALID,
    EXIT_OK,
    Command,
    print_json,
    rooted,
)
from chamberlain.wiring.router import build_runtime
from chamberlain.wiring.startup import open_app


def _setup_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "provider",
        nargs="?",
        choices=["select", "status", "agent", "thunderbird", "google", "icloud"],
    )
    parser.add_argument("options", nargs=argparse.REMAINDER, help="provider setup options")


@rooted(missing=EXIT_INVALID)
def _setup(root: Path, args: argparse.Namespace, out: TextIO) -> int:
    return provider_setup(args.provider, args.options, root, out)


def _agent_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("name", nargs="?", choices=list(AGENT_NAMES))


@rooted()
def _agent(root: Path, args: argparse.Namespace, out: TextIO) -> int:
    """`chamberlain agent [codex|claude]`: the setting takes effect at the next tick; a running
    viewer keeps the old one until it is restarted."""
    changed = args.name is not None and set_agent(root, args.name)
    released = None
    if changed:
        with closing(open_app(root)) as app, transaction(app.context.db):
            released = dispatch_policy.release_for_switch(app.context)
    tick = load_connections(root).tick
    print_json(
        out,
        {
            "agent": tick.agent,
            "model": agent_model(tick.agent),
            "dispatches": tick.dispatches,
            "changed": changed,
            "released": released,
        },
    )
    return EXIT_OK


@rooted(plain=True, missing=EXIT_INVALID)
def _status(root: Path, args: argparse.Namespace, out: TextIO) -> int:
    config = load_connections(root)
    ports = build_runtime(config, root, SystemClock()).sources
    bindings = {**ports.mail, **ports.calendar, **ports.contacts}
    sources: dict[str, Any] = {}
    for name, source in sorted(config.sources.items()):
        row: dict[str, Any] = {
            "enabled": source.enabled,
            "kind": source.kind,
            "capabilities": [],
        }
        if source.enabled and name in bindings:
            try:
                row["capabilities"] = (
                    bindings[name].capabilities(name).model_dump(mode="json")["capabilities"]
                )
            except ChamberlainError as error:
                row["error"] = error.code.value
        sources[name] = row
    print_json(out, {"sources": sources})
    return EXIT_OK


SETUP = Command(
    "setup",
    "configure a calendar or Thunderbird connection",
    _setup,
    _setup_arguments,
)

AGENT = Command(
    "agent",
    "show or choose the agent that runs the passes",
    _agent,
    _agent_arguments,
)

STATUS = Command(
    "status",
    "list configured sources and connector capabilities",
    _status,
)
