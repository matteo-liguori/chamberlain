"""Dispatch setup choices, progress checks and the existing provider commands."""

import argparse
from contextlib import redirect_stdout
from functools import partial
from pathlib import Path
from typing import TextIO

from chamberlain.agents import AGENT_NAMES
from chamberlain.connections import agent_setup
from chamberlain.connections.build import BRIDGE_DIR_NAME
from chamberlain.connections.load import add_sources
from chamberlain.connections.onboarding import SetupProvider, setup_select, setup_status
from chamberlain.connectors.caldav import setup as icloud_setup
from chamberlain.connectors.google_calendar import setup as google_setup
from chamberlain.connectors.thunderbird import setup as thunderbird_setup
from chamberlain.schema.errors import ChamberlainError


def _onboarding(command: str, argv: list[str], data_root: Path, out: TextIO) -> int:
    parser = argparse.ArgumentParser(prog=f"chamberlain setup {command}")
    if command == "select":
        parser.add_argument("providers", nargs="+", type=SetupProvider, choices=list(SetupProvider))
        parser.add_argument("--google-account", metavar="EMAIL")
        parser.add_argument("--apple-id", metavar="EMAIL")
    with redirect_stdout(out):
        args = parser.parse_args(argv)
    try:
        state = (
            setup_select(
                data_root,
                args.providers,
                google_account=args.google_account,
                apple_id=args.apple_id,
            )
            if command == "select"
            else setup_status(data_root)
        )
    except ChamberlainError as error:
        print(error.message, file=out)
        if error.fix:
            print(error.fix, file=out)
        return 2
    out.write(state.model_dump_json(indent=2, exclude_none=True) + "\n")
    return 0


def _agent(argv: list[str], data_root: Path, out: TextIO) -> int:
    parser = argparse.ArgumentParser(prog="chamberlain setup agent")
    parser.add_argument("app", choices=list(AGENT_NAMES))
    parser.add_argument("--apply", action="store_true", help="write the file (default: show it)")
    parser.add_argument(
        "--project", type=Path, help="the project folder for the agent configuration"
    )
    parser.add_argument("--config", type=Path, help="codex: the config.toml (default ~/.codex)")
    with redirect_stdout(out):
        args = parser.parse_args(argv)
    try:
        if args.app == "codex":
            lines = agent_setup.setup_codex(
                data_root, apply=args.apply, config=args.config, project=args.project
            )
        else:
            lines = agent_setup.setup_claude(data_root, apply=args.apply, project=args.project)
    except ChamberlainError as error:
        print(f"{error.message} {error.fix}".rstrip(), file=out)
        return 2
    print("\n".join(lines), file=out)
    return 0


def provider_setup(provider: str | None, argv: list[str], data_root: Path, out: TextIO) -> int:
    """Pass existing provider flags through, using the harness root for their defaults."""
    try:
        if provider is None or provider in ("select", "status"):
            return _onboarding(provider or "status", argv, data_root, out)
        if provider == "agent":
            return _agent(argv, data_root, out)
        if provider == "thunderbird":
            with redirect_stdout(out):
                return thunderbird_setup.main(
                    ["--bridge-dir", str(data_root / BRIDGE_DIR_NAME), *argv]
                )
        if provider == "google":
            setup = google_setup.main
        elif provider == "icloud":
            setup = partial(icloud_setup.main, add=add_sources)
        else:
            print(
                f"Unknown provider: {provider}. Choose agent, thunderbird, google or icloud.",
                file=out,
            )
            return 2
        # Regular messages go to the caller, while input and getpass use the actual terminal.
        return setup(["--data", str(data_root), *argv], say=lambda text: print(text, file=out))
    except SystemExit as error:
        # A provider's ArgumentParser exits on help or malformed arguments.
        return error.code if isinstance(error.code, int) else 1
