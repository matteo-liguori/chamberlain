"""`config` and `updates`: the connection profile, and the local release information."""

import argparse
from pathlib import Path
from typing import TextIO

from chamberlain.connections import build_runtime, load_connections, to_document
from chamberlain.connections.load import add_test_calendar
from chamberlain.ports.clock import SystemClock
from chamberlain.schema.errors import ChamberlainError, ErrorCode
from chamberlain.surface.commands.base import EXIT_OK, Command, print_json, rooted
from chamberlain.surface.config_updates import config_migrate, report_guide, updates


class _NoSecrets:
    """A credential store that holds nothing, so `config validate` never touches the real one."""

    def get(self, service: str, name: str) -> str | None:
        return None

    def set(self, service: str, name: str, value: str) -> None:
        raise ChamberlainError(ErrorCode.CONFIG_INVALID, "Validation does not save secrets.")

    def delete(self, service: str, name: str) -> bool:
        return False


def _config_arguments(parser: argparse.ArgumentParser) -> None:
    actions = parser.add_subparsers(dest="action", required=True)
    actions.add_parser("validate", help="check the connection profile")
    actions.add_parser("show", help="print the connection profile")
    guide = actions.add_parser("report-guide", help="upgrade a private report layout")
    guide.add_argument(
        "--apply", action="store_true", help="back up and upgrade the private layout"
    )
    migration = actions.add_parser("migrate", help="preview or apply the local store upgrade")
    migration.add_argument("--apply", action="store_true")
    enroll = actions.add_parser(
        "add-test-calendar", help="enroll an existing calendar for live tests"
    )
    enroll.add_argument("source", help="configured calendar source ID, such as calendar:work")


@rooted()
def _config(root: Path, args: argparse.Namespace, out: TextIO) -> int:
    if args.action == "migrate":
        return config_migrate(root, apply=args.apply, out=out)
    if args.action == "report-guide":
        return report_guide(root, apply=args.apply, out=out)
    if args.action == "add-test-calendar":
        backup = add_test_calendar(root, args.source)
        result = {"ok": True, "source": args.source, "changed": backup is not None}
        if backup is not None:
            result["backup"] = str(backup)
        print_json(out, result)
        return EXIT_OK
    connections = load_connections(root)
    if args.action == "show":
        print_json(out, to_document(connections))
        return EXIT_OK
    runtime = build_runtime(connections, root, SystemClock(), secrets=_NoSecrets())
    print_json(
        out,
        {
            "ok": True,
            "sources": {
                source_id: {"kind": source.kind, "enabled": source.enabled}
                for source_id, source in sorted(connections.sources.items())
            },
            "connectors": runtime.sources.source_ids(),
        },
    )
    return EXIT_OK


def _updates_arguments(parser: argparse.ArgumentParser) -> None:
    actions = parser.add_subparsers(dest="action", required=True)
    actions.add_parser("notes", help="read an annotated release tag").add_argument("tag")


def _private_guide(args: argparse.Namespace) -> bool:
    """The private report layout stays upgradable in rehearsal."""
    return args.action == "report-guide"


CONFIG = Command(
    "config",
    "check or manage the connection profile",
    _config,
    _config_arguments,
    blocked_in_rehearsal=True,
    rehearsal_exempt=_private_guide,
)

UPDATES = Command(
    "updates",
    "inspect local release information",
    updates,
    _updates_arguments,
)
