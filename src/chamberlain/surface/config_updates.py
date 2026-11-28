"""CLI commands for a local store migration and release notes."""

import argparse
import json
import tempfile
from importlib import resources
from pathlib import Path
from typing import TextIO

from chamberlain.connections.load import atomic_write
from chamberlain.connections.migrate_config import migrate_config
from chamberlain.dataroot import refuse_inside_checkout
from chamberlain.runs.template import parse_template, private_path
from chamberlain.runs.updates import release_notes
from chamberlain.schema.envelope import error_reply
from chamberlain.schema.errors import ChamberlainError, ErrorCode


def _error(out: TextIO, error: ChamberlainError) -> int:
    out.write(error_reply(error).model_dump_json(exclude_none=True) + "\n")
    return 1


def config_migrate(data_root: Path, *, apply: bool, out: TextIO) -> int:
    """Preview the numbered upgrade, or apply it with a backup."""
    try:
        result = migrate_config(data_root, apply=apply)
    except ChamberlainError as error:
        return _error(out, error)
    out.write(
        json.dumps(
            {
                "mode": "apply" if apply else "preview",
                "profile": str(result.profile) if result.profile else None,
                "store_version": result.store_version,
                "pending": result.pending,
                "applied": result.applied,
                "backup": str(result.backup) if result.backup else None,
            },
            indent=2,
        )
        + "\n"
    )
    return 0


def report_guide(data_root: Path, *, apply: bool, out: TextIO) -> int:
    """Offer the shipped daily guide, explicitly replacing only a valid version-1 layout."""
    root = refuse_inside_checkout(data_root)
    path = private_path(root)
    backup = None
    try:
        if path.is_file():
            old = path.read_bytes()
            version = parse_template(old.decode("utf-8-sig")).version
        else:
            old = None
            version = None
        change = version == 1
        if apply and change and old is not None:
            guide = (
                resources.files("chamberlain.runs")
                .joinpath("report_default.yaml")
                .read_text(encoding="utf-8")
            )
            if parse_template(guide).version != 2:
                raise ValueError("The packaged daily guide is unavailable.")
            backups = root / "backups"
            backups.mkdir(exist_ok=True)
            saved = Path(tempfile.mkdtemp(prefix="report-guide-", dir=backups))
            backup = saved / path.name
            backup.write_bytes(old)
            if path.read_bytes() != old:
                raise ValueError("The report layout changed during preparation. Try again.")
            atomic_write(path, guide, newline="\n")
    except (OSError, ValueError) as error:
        return _error(
            out,
            ChamberlainError(
                ErrorCode.CONFIG_INVALID,
                "Could not upgrade the private report layout.",
                detail=str(error)[:180],
            ),
        )
    out.write(
        json.dumps(
            {
                "path": str(path),
                "version": 2 if apply and change else version,
                "would_upgrade": change and not apply,
                "backup": str(backup) if backup else None,
            },
            indent=2,
        )
        + "\n"
    )
    return 0


def updates(args: argparse.Namespace, out: TextIO) -> int:
    """Print the notes from an exact local release tag."""
    try:
        notes = release_notes(args.tag)
        if notes is None:
            raise ChamberlainError(
                ErrorCode.SOURCE_UNAVAILABLE,
                "The local tag has no release notes or is absent.",
                field="tag",
                fix="Use an annotated release tag present in this checkout.",
            )
    except ChamberlainError as error:
        return _error(out, error)
    out.write(notes + "\n")
    return 0
