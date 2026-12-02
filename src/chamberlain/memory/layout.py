"""What may live in each folder of the data root (M-25). The one place to add a legitimate file.

Each folder lists the file names it allows (exact names or `fnmatch` patterns) and its
sub-folders. A sub-folder is either policed itself (a nested `Folder`) or `KEPT`: allowed, and
never looked inside. Everything else found in a policed folder is a stray, which the sweeper
moves to quarantine (M-26). To allow a new file, add one line to the folder its writer uses.

Names are written out here rather than imported, because several writers live in packages the
memory track may not import; the comment beside each names the writer.
"""

import os
from collections.abc import Iterator, Mapping
from dataclasses import dataclass, field
from fnmatch import fnmatchcase
from pathlib import Path, PurePath

from chamberlain.dataroot import AGENTS_DIR, MODELS_DIR, PENDING_REHEARSAL_MARKER, REHEARSAL_MARKER
from chamberlain.memory.artifacts import ARTIFACTS_DIR, LEASES_DIR, RUN_DIR
from chamberlain.store.db import DB_NAME

YOUNG_FILE_MINUTES = 10
"""Inside a policed sub-folder a file or folder this fresh is left alone: a writer may be half-way
through an atomic write (`*.tmp`, `*.partial`, `*.staged`), or the agent may still be at work."""


@dataclass(frozen=True)
class Folder:
    files: tuple[str, ...] = ()
    folders: Mapping[str, "Folder | None"] = field(default_factory=dict[str, "Folder | None"])
    """Sub-folder name or pattern -> its own rules, or `KEPT` (None) for "never looked inside"."""

    def allows_file(self, name: str) -> bool:
        return any(fnmatchcase(name, pattern) for pattern in self.files)

    def folder(self, name: str) -> "tuple[bool, Folder | None]":
        """`(allowed, rules)` for a sub-folder of this name."""
        for pattern, rules in self.folders.items():
            if fnmatchcase(name, pattern):
                return True, rules
        return False, None


KEPT = None
"""A folder that is allowed and never looked inside."""

CONFIG = Folder(
    files=(
        "connections.yaml",  # connections/load.py
        "owner-instructions.yaml",  # attention/owner_rules.py
        "report-template.yaml",  # runs/template.py
        "*.as-imported-*",  # v1: the owner's files as the importer first brought them over
    ),
    folders={"guidance": Folder(files=("*.yaml",))},  # attention/overrides.py: owner patches
)
BACKUPS = Folder(
    files=("daily-*.sqlite3", "weekly-*.sqlite3"),  # memory/backups.py slots; `rotate` prunes
    # importer/seed_recognise.py: the store before v1's hints were applied. Kept by the owner
    # ruling that what the v1 to v2 migration records stays.
    folders={"seed-recognise-*": KEPT},
)
LOGS = Folder(
    # surface/schedule_install.py writes tick.err (macOS launch agent); `rotate` ages them all
    files=("tick.err", "*.log"),
    folders={"live-test": Folder(files=("*.json", "*.md"))},  # livetest/report.py
)
RUN = Folder(
    files=(
        "viewer.json",  # surface/viewer/presence.py
        "viewer-page.json",
        "viewer-requests.json",
        "viewer-launch.json",
        "viewer-restart.json",
        "viewer.token",  # writes/confirm.py
        "*.tmp",  # atomic writes; the sweeper's `rotate` deletes them after an hour
        "thunderbird-closed",  # connectors/thunderbird/update.py
        "livetest-fault.json",  # livetest/env.py, consumed by the native host
        "tick-task.xml",  # surface/schedule_install.py (Windows task definition)
        "codex-running",  # surface/rehearsal.py, in a rehearsal copy only
        "transcript.jsonl",
        "codex.stderr.log",
    ),
    folders={
        "viewer-browser": KEPT,  # the viewer's browser profile (M-27a trims it)
        "owl-freshness": Folder(files=("*.lock",)),  # connections/owl_freshness.py
        "codex-fallback-*": KEPT,  # surface/agent/app_server.py, a private turn's token folder
    },
)
BRIDGE = Folder(
    files=(
        "runtime.json",  # connectors/thunderbird/native_host.py
        "native-host.cmd",  # connectors/thunderbird/setup.py launcher (Windows)
        "native-host",  # the same launcher elsewhere
        "chamberlain-bridge-*.xpi",  # the built add-on
        "chamberlain_thunderbird_bridge.json",  # the native host manifest, by default here
    ),
    folders={
        "manifest": Folder(files=("chamberlain_thunderbird_bridge.json",)),
        "build": KEPT,  # the add-on build's staging folder, removed after each build
    },
)
AGENTS = Folder(
    folders={
        # surface/agent/claude.py: the Claude agent's working folder. It is also the agent's
        # current folder, so loose files it writes land here and are quarantined.
        "claude": Folder(files=("mcp.json", "CLAUDE.md")),
    },
)
ROOT = Folder(
    files=(
        DB_NAME,
        f"{DB_NAME}-wal",
        f"{DB_NAME}-shm",
        REHEARSAL_MARKER,
        PENDING_REHEARSAL_MARKER,
    ),
    folders={
        "config": CONFIG,
        ARTIFACTS_DIR: KEPT,  # the sweeper's own blob rules (M-29)
        LEASES_DIR: KEPT,  # the sweeper's own lease rules
        "backups": BACKUPS,
        "logs": LOGS,
        "quarantine": KEPT,  # the sweeper's own quarantine
        RUN_DIR: RUN,
        "bridge": BRIDGE,
        "import": KEPT,  # importer/: the v1 snapshot, migration state, report (owner ruling)
        "secrets": Folder(files=("*.json",)),  # connectors/calendar_support/secrets.py
        "exports": Folder(files=("*.zip",)),  # export/thread.py; deleted after EXPORT_DAYS
        MODELS_DIR: Folder(folders={"dictation": KEPT}),  # dictation/model.py
        AGENTS_DIR: AGENTS,
    },
)
"""The fixed layout of the data root (M-25, board ruling R9)."""


def allowed(relative: PurePath, *, is_dir: bool) -> bool:
    """Whether a path under the data root, given relative to it, belongs there."""
    rules: Folder | None = ROOT
    parts = relative.parts
    for index, name in enumerate(parts):
        if rules is None:
            return True
        if index == len(parts) - 1 and not is_dir:
            return rules.allows_file(name)
        ok, rules = rules.folder(name)
        if not ok:
            return False
    return True


def _is_link(path: Path) -> bool:
    return path.is_symlink() or path.is_junction()


def _young(path: Path, now: float) -> bool:
    try:
        return path.stat().st_mtime > now - YOUNG_FILE_MINUTES * 60
    except OSError:
        return False


def strays(root: Path, now: float) -> list[Path]:
    """Everything under `root` that its folder does not allow, outermost first.

    Only reads. A link or junction is judged by its own name and never followed, so nothing
    outside the data root is ever named. A stray folder is named once, not its contents.
    """
    if not root.is_dir() or _is_link(root):
        return []
    return list(_walk(root, ROOT, now, top=True))


def _walk(folder: Path, rules: Folder, now: float, *, top: bool) -> Iterator[Path]:
    try:
        entries = sorted(folder.iterdir())
    except OSError:
        return
    for entry in entries:
        link = _is_link(entry)
        if not link and entry.is_dir():
            ok, inner = rules.folder(entry.name)
            if not ok:
                if top or not _young(entry, now):
                    yield entry
            elif inner is not None:
                yield from _walk(entry, inner, now, top=False)
        elif link and rules.folder(entry.name)[0]:
            continue
        elif not rules.allows_file(entry.name) and (top or link or not _young(entry, now)):
            yield entry


def relative_name(root: Path, original: str) -> str:
    """How a quarantined path is named to the agent: relative to the data root, `/`-separated."""
    try:
        return Path(original).relative_to(root).as_posix()
    except ValueError:
        return os.path.basename(original)
