"""The data root must never sit inside the code checkout.

Private mail, calendar data and tokens live in the data root. If it were inside the folder that
holds the code, or inside a Git work tree that holds the code, one careless `git add .` could
publish it. Every entry point that opens the data root calls `refuse_inside_checkout` first.
"""

import json
import os
import re
import stat
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import cast

from chamberlain.domain.timefmt import parse, ts
from chamberlain.ports.clock import Clock, SystemClock
from chamberlain.schema.errors import ChamberlainError, ErrorCode

REHEARSAL_SUFFIX = "-rehearsal"
REHEARSAL_MARKER = "rehearsal.json"
PENDING_REHEARSAL_MARKER = "rehearsal.pending.json"
REHEARSAL_LIFETIME = timedelta(hours=24)
VIEWER_BROWSER_DIR = Path("run", "viewer-browser")
AGENTS_DIR = "agents"
"""The agents' working folders (`agents/claude`: the Claude pass agent's rules and tool config);
kept by the storage sweeper."""
MODELS_DIR = "models"
"""Downloaded local models (the dictation speech model); kept by the storage sweeper."""


@dataclass(frozen=True)
class RehearsalInfo:
    of: Path
    started_at: datetime
    id: str

    @property
    def expires_at(self) -> datetime:
        return self.started_at + REHEARSAL_LIFETIME

    def marker(self) -> bytes:
        value = {"of": str(self.of), "started_at": ts(self.started_at), "id": self.id}
        return json.dumps(value).encode()


def absolute_path(path: Path) -> Path:
    """Normalize the spelling while retaining links for validation."""
    return Path(os.path.abspath(path))


def is_link(info: os.stat_result) -> bool:
    return stat.S_ISLNK(info.st_mode) or bool(
        getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
    )


def check_plain_path(path: Path, *, directory: bool) -> None:
    """Reject links, junctions, special files and hard-linked files before use."""
    info = path.lstat()
    valid = (
        stat.S_ISDIR(info.st_mode)
        if directory
        else (stat.S_ISREG(info.st_mode) and info.st_nlink == 1)
    )
    if is_link(info) or not valid:
        raise ChamberlainError(
            ErrorCode.CONFIG_INVALID,
            f"A rehearsal needs an ordinary {'directory' if directory else 'file'} at {path}.",
            field="data",
        )


def rehearsal_path(root: Path) -> Path:
    return root.with_name(root.name + REHEARSAL_SUFFIX)


def read_rehearsal_marker(root: Path, *, pending: bool = False) -> RehearsalInfo | None:
    """Read a marker and verify that its claimed origin has exactly this sibling."""
    root = absolute_path(root)
    marker = root / (PENDING_REHEARSAL_MARKER if pending else REHEARSAL_MARKER)
    try:
        try:
            check_plain_path(marker, directory=False)
        except FileNotFoundError:
            return None
        refuse_inside_checkout(root)
        check_plain_path(root, directory=True)
        value: object = json.loads(marker.read_bytes()) if marker.stat().st_size <= 4096 else None
        if not isinstance(value, dict) or root.resolve(strict=True) != root:
            raise ValueError
        fields = cast("dict[str, object]", value)
        of, started, generation = fields.get("of"), fields.get("started_at"), fields.get("id")
        if not (isinstance(of, str) and isinstance(started, str) and isinstance(generation, str)):
            raise ValueError
        original = Path(of)
        if (
            not original.name
            or not original.is_absolute()
            or absolute_path(original) != original
            or original.name.casefold().endswith(REHEARSAL_SUFFIX)
            or rehearsal_path(original) != root
            or not re.fullmatch(r"[0-9a-f]{32}", generation)
        ):
            raise ValueError
        started_at = parse(started)
        if started_at.tzinfo is None or ts(started_at) != started:
            raise ValueError
        info = RehearsalInfo(original, started_at, generation)
        if info.expires_at <= started_at:
            raise ValueError
        return info
    except (OSError, ValueError, OverflowError) as error:
        raise ChamberlainError(
            ErrorCode.CONFIG_INVALID, "The rehearsal marker is invalid.", field="data"
        ) from error


def rehearsal_info(root: Path, *, clock: Clock | None = None) -> RehearsalInfo | None:
    """Check identity and expiry before an entry point opens or initializes a copy."""
    info = read_rehearsal_marker(root)
    if info is None:
        if not (
            absolute_path(root).name.casefold().endswith(REHEARSAL_SUFFIX)
            or root.resolve().name.casefold().endswith(REHEARSAL_SUFFIX)
        ):
            return None
        raise ChamberlainError(
            ErrorCode.CONFIG_INVALID,
            "The rehearsal copy is missing or being prepared or removed.",
            fix="Start a rehearsal from the live data root or wait for the current command.",
            field="data",
        )
    now = (clock or SystemClock()).now()
    if now < info.started_at:
        raise ChamberlainError(
            ErrorCode.CONFIG_INVALID, "The rehearsal start is in the future.", field="data"
        )
    if now >= info.expires_at:
        raise ChamberlainError(
            ErrorCode.CONFIG_INVALID,
            "The rehearsal copy expired after 24 hours.",
            fix="Reset the expired copy if it is still present, then start a new rehearsal.",
            field="data",
        )
    return info


def is_rehearsal(root: Path, *, clock: Clock | None = None) -> bool:
    """Whether this root contains an active rehearsal, with failed checks raised."""
    return rehearsal_info(root, clock=clock) is not None


def checkout_root() -> Path | None:
    """The nearest Git work tree around this package, when it runs from a source checkout."""
    return next((p for p in Path(__file__).resolve().parents if (p / ".git").exists()), None)


def code_folders() -> tuple[Path, ...]:
    """The folder holding the package, and the nearest Git work tree around it (if any)."""
    root = checkout_root()
    return (Path(__file__).resolve().parent.parent, *((root,) if root else ()))


def _inside(path: Path, folder: Path) -> bool:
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
        if _inside(path, folder):
            raise ChamberlainError(
                ErrorCode.CONFIG_INVALID,
                f"The data folder {path} is inside the code folder {folder}. Private mail and "
                "calendar data could be committed to Git by accident.",
                fix="Choose a data folder outside the code checkout, for example a folder "
                "next to it, and pass it with --data or CHAMBERLAIN_DATA.",
                field="data",
            )
    return path


def data_root_arg(data: str | None) -> Path:
    """The `--data` value or `CHAMBERLAIN_DATA`, refused when inside the checkout."""
    root = data or os.environ.get("CHAMBERLAIN_DATA")
    if not root:
        raise ChamberlainError(
            ErrorCode.CONFIG_INVALID,
            "Give the data root with --data or CHAMBERLAIN_DATA.",
            field="data",
        )
    return refuse_inside_checkout(root)
