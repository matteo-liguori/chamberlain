"""Read-only sizes of the private data root and the viewer's browser profile."""

import os
import stat
from pathlib import Path

from chamberlain.dataroot import VIEWER_BROWSER_DIR, is_link


def tree_bytes(root: Path) -> int:
    """Sum regular file sizes, skipping links and files disappearing during the scan."""
    total = 0
    pending = [root]
    while pending:
        directory = pending.pop()
        try:
            info = directory.lstat()
            if is_link(info) or not stat.S_ISDIR(info.st_mode):
                continue
            with os.scandir(directory) as entries:
                for entry in entries:
                    try:
                        info = entry.stat(follow_symlinks=False)
                    except OSError:
                        continue
                    if is_link(info):
                        continue
                    if stat.S_ISDIR(info.st_mode):
                        pending.append(Path(entry.path))
                    elif stat.S_ISREG(info.st_mode):
                        total += info.st_size
        except OSError:
            continue
    return total


def viewer_browser_bytes(data_root: Path) -> int:
    """Count the private viewer profile without following a redirected parent directory."""
    profile = data_root / VIEWER_BROWSER_DIR
    try:
        if any(is_link(path.lstat()) for path in (data_root, profile.parent)):
            return 0
    except OSError:
        return 0
    return tree_bytes(profile)
