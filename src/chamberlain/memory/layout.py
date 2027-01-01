"""What may live in each folder of the data root (M-25). The one place to add a legitimate file.

`FILES` maps each policed folder (relative to the data root, `/`-separated; "" is the root) to the
file names it allows (exact names or `fnmatch` patterns). `KEPT` lists folders that are allowed and
never looked inside. A folder in neither is a stray, as is any file its folder does not allow; the
sweeper moves strays to quarantine (M-26). To allow a new file, add one line beside its writer.

A name that code writes comes from `dataroot.py`, which the writer imports too: a name that
differed here would send a live file to quarantine. The comment beside the rest names the writer.
"""

import os
from fnmatch import fnmatchcase
from pathlib import Path

from chamberlain.dataroot import (
    AGENTS_DIR,
    BRIDGE_DIR,
    BRIDGE_RUNTIME_FILE,
    CLAUDE_MCP_FILE,
    CLAUDE_RULES_FILE,
    CONFIG_DIR,
    EXPORTS_DIR,
    FAULT_FILE,
    MODELS_DIR,
    OWNER_RULES_FILE,
    PROFILE_FILE,
    QUARANTINE_DIR,
    REPORT_TEMPLATE_FILE,
    REQUESTS_DIR,
    SETUP_FILE,
    THUNDERBIRD_CLOSED_FILE,
    VIEWER_DEVICES_FILE,
    VIEWER_LAUNCH_FILE,
    VIEWER_PAGE_FILE,
    VIEWER_REQUESTS_FILE,
    VIEWER_RESTART_FILE,
    VIEWER_STATE_FILE,
    VIEWER_TOKEN_FILE,
)
from chamberlain.memory.artifacts import ARTIFACTS_DIR, LEASES_DIR, RUN_DIR
from chamberlain.store.db import DB_NAME

YOUNG_FILE_MINUTES = 10
"""Inside a policed sub-folder a file or folder this fresh is left alone: a writer may be half-way
through an atomic write (`*.tmp`, `*.partial`, `*.staged`), or the agent may still be at work."""

_HOST_MANIFEST = "chamberlain_thunderbird_bridge.json"

FILES: dict[str, tuple[str, ...]] = {
    "": (DB_NAME, f"{DB_NAME}-wal", f"{DB_NAME}-shm"),
    CONFIG_DIR: (
        PROFILE_FILE,
        OWNER_RULES_FILE,
        REPORT_TEMPLATE_FILE,
        SETUP_FILE,
        "*.as-imported-*",  # v1: the owner's files as the importer first brought them over
    ),
    f"{CONFIG_DIR}/guidance": ("*.yaml",),  # attention/overrides.py: owner patches
    "backups": ("daily-*.sqlite3", "weekly-*.sqlite3"),  # memory/backups.py slots; `rotate` prunes
    # surface/schedule_install.py writes tick.err (macOS launch agent); `rotate` ages them all
    "logs": ("tick.err", "*.log"),
    "logs/live-test": ("*.json", "*.md"),  # livetest/report.py
    "logs/agent-view": ("*.json", "*.md"),  # agentview/commands.py
    RUN_DIR: (
        VIEWER_STATE_FILE,
        VIEWER_PAGE_FILE,
        VIEWER_REQUESTS_FILE,
        VIEWER_LAUNCH_FILE,
        VIEWER_RESTART_FILE,
        VIEWER_TOKEN_FILE,
        VIEWER_DEVICES_FILE,
        "*.tmp",  # atomic writes; the sweeper's `rotate` deletes them after an hour
        THUNDERBIRD_CLOSED_FILE,
        FAULT_FILE,
        "tick-task.xml",  # surface/schedule_install.py (Windows task definition)
    ),
    f"{RUN_DIR}/owl-freshness": ("*.lock",),  # connections/owl_freshness.py
    BRIDGE_DIR: (
        BRIDGE_RUNTIME_FILE,
        "native-host.cmd",  # connectors/thunderbird/setup.py launcher (Windows)
        "native-host",  # the same launcher elsewhere
        "chamberlain-bridge-*.xpi",  # the built add-on
        _HOST_MANIFEST,  # the native host manifest, by default here
    ),
    f"{BRIDGE_DIR}/manifest": (_HOST_MANIFEST,),
    EXPORTS_DIR: ("*.zip",),  # export/thread.py; deleted after EXPORT_DAYS
    MODELS_DIR: (),  # holds only dictation/ and read-aloud/, kept below
    # surface/agent/claude.py: the Claude agent's working folder. It is also the agent's
    # current folder, so loose files it writes land here and are quarantined.
    AGENTS_DIR: (),
    f"{AGENTS_DIR}/claude": (CLAUDE_MCP_FILE, CLAUDE_RULES_FILE),
}
KEPT = (
    ARTIFACTS_DIR,  # the sweeper's own blob rules (M-29)
    LEASES_DIR,  # the sweeper's own lease rules
    QUARANTINE_DIR,
    REQUESTS_DIR,
    "import",  # importer/: the v1 snapshot, migration state, report (owner ruling)
    f"{RUN_DIR}/viewer-browser",  # the viewer's browser profile (M-27a trims it)
    f"{RUN_DIR}/codex-fallback-*",  # surface/agent/app_server.py, a private turn's token folder
    f"{BRIDGE_DIR}/build",  # the add-on build's staging folder, removed after each build
    f"{MODELS_DIR}/dictation",  # dictation/model.py
    f"{MODELS_DIR}/read-aloud",  # readaloud/engine.py
)


def _is_link(path: Path) -> bool:
    return path.is_symlink() or path.is_junction()


def _young(path: Path, now: float) -> bool:
    try:
        return path.stat().st_mtime > now - YOUNG_FILE_MINUTES * 60
    except OSError:
        return False


def strays(root: Path, now: float) -> list[Path]:
    """Everything under `root` that its folder does not allow.

    Only reads. A link or junction is judged by its own name and never followed, so nothing
    outside the data root is ever named. A stray folder is named once, not its contents.
    """
    if not root.is_dir() or _is_link(root):
        return []
    found: list[Path] = []
    for here, dirs, files in os.walk(root):
        folder = Path(here)
        top = folder == root
        relative = "" if top else folder.relative_to(root).as_posix()
        descend: list[str] = []
        for name in sorted(dirs + files):
            path = folder / name
            child = f"{relative}/{name}".lstrip("/")
            link = _is_link(path)
            is_dir = not link and path.is_dir()
            if is_dir and child in FILES:
                descend.append(name)
                continue
            if (is_dir or link) and any(fnmatchcase(child, kept) for kept in KEPT):
                continue
            if (link and child in FILES) or (
                not is_dir and any(fnmatchcase(name, pattern) for pattern in FILES[relative])
            ):
                continue
            if top or link or not _young(path, now):
                found.append(path)
        dirs[:] = descend
    return found


def relative_name(root: Path, original: str) -> str:
    """How a quarantined path is named to the agent: relative to the data root, `/`-separated."""
    try:
        return Path(original).relative_to(root).as_posix()
    except ValueError:
        return os.path.basename(original)
