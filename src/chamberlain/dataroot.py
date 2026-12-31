"""The data root must never sit inside the code checkout.

Private mail, calendar data and tokens live in the data root. If it were inside the folder that
holds the code, or inside a Git work tree that holds the code, one careless `git add .` could
publish it. Every entry point that opens the data root calls `refuse_inside_checkout` first.
"""

import argparse
import os
import stat
from pathlib import Path

from chamberlain.schema.errors import ChamberlainError, ErrorCode

DATA_ENV = "CHAMBERLAIN_DATA"
VIEWER_BROWSER_DIR = Path("run", "viewer-browser")
AGENTS_DIR = "agents"
"""The agents' working folders (`agents/claude`: the Claude pass agent's rules and tool config);
kept by the storage sweeper."""
MODELS_DIR = "models"
"""Downloaded local models (dictation's speech model, the read-aloud voice); kept by the storage
sweeper."""

OWNER_RULES_FILE = "owner-instructions.yaml"
"""The owner's own rules, in `config/`."""
REPORT_TEMPLATE_FILE = "report-template.yaml"
"""The owner's report template, in `config/`."""
VIEWER_REQUESTS_FILE = "viewer-requests.json"
"""A reply queued for a live viewer page, in `run/`."""


def is_link(info: os.stat_result) -> bool:
    return stat.S_ISLNK(info.st_mode) or bool(
        getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
    )


def add_data_option(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--data", help=f"the data root (default: {DATA_ENV})")


def given_root(data: str | None) -> str | None:
    """The `--data` value, else `CHAMBERLAIN_DATA`."""
    return data or os.environ.get(DATA_ENV)


def checkout_root() -> Path | None:
    """The nearest Git work tree around this package, when it runs from a source checkout."""
    return next((p for p in Path(__file__).resolve().parents if (p / ".git").exists()), None)


def code_folders() -> tuple[Path, ...]:
    """The folder holding the package, and the nearest Git work tree around it (if any)."""
    root = checkout_root()
    return (Path(__file__).resolve().parent.parent, *((root,) if root else ()))


def inside(path: Path, folder: Path) -> bool:
    """`path` is `folder` or lies in it, links followed."""
    child = os.path.normcase(os.path.realpath(path))
    top = os.path.normcase(os.path.realpath(folder))
    try:
        return os.path.commonpath([child, top]) == top
    except ValueError:  # another drive
        return False


def refuse_inside_checkout(
    data_root: Path | str, *, folders: tuple[Path, ...] | None = None
) -> Path:
    """Return the data root, or raise `config.invalid` when it is inside the code checkout."""
    path = Path(data_root)
    for folder in code_folders() if folders is None else folders:
        if inside(path, folder):
            raise ChamberlainError(
                ErrorCode.CONFIG_INVALID,
                f"The data folder {path} is inside the code folder {folder}. Private mail and "
                "calendar data could be committed to Git by accident.",
                fix="Choose a data folder outside the code checkout, for example a folder "
                f"next to it, and pass it with --data or {DATA_ENV}.",
                field="data",
            )
    return path


def data_root_arg(data: str | None) -> Path:
    """The `--data` value or `CHAMBERLAIN_DATA`, refused when inside the checkout."""
    root = given_root(data)
    if not root:
        raise ChamberlainError(
            ErrorCode.CONFIG_INVALID,
            f"Give the data root with --data or {DATA_ENV}.",
            field="data",
        )
    return refuse_inside_checkout(root)
