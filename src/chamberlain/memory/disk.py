"""Read-only sizes of the private data root and the viewer's browser profile."""

import os
import shutil
import stat
import sys
import time
from collections.abc import Callable
from pathlib import Path

from chamberlain.dataroot import VIEWER_BROWSER_DIR, is_link
from chamberlain.limits import VIEWER_PROFILE_MAX_BYTES

SIZE_CACHE_SECONDS = 60.0
REGENERABLE_DIRS = frozenset(
    name.casefold()
    for name in (
        "component_crx_cache",
        "optimization_guide_model_store",
        "CertificateRevocation",
        "WasmTtsEngine",
        "Safe Browsing",
        "Cache",
        "Code Cache",
        "GPUCache",
        "GrShaderCache",
        "ShaderCache",
    )
)
"""Chromium downloads and caches it fetches again. Nothing else in the profile is ever trimmed."""

_sizes: dict[str, tuple[float, int]] = {}
_clock: Callable[[], float] = time.monotonic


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
    return cached_tree_bytes(profile)


def cached_tree_bytes(root: Path) -> int:
    """`tree_bytes`, reused for 60 seconds so a large tree is not walked on every call."""
    key = str(root)
    now = _clock()
    found = _sizes.get(key)
    if found is not None and 0 <= now - found[0] < SIZE_CACHE_SECONDS:
        return found[1]
    size = tree_bytes(root)
    _sizes[key] = (now, size)
    return size


def profile_in_use(profile: Path) -> bool:
    """Whether a Chromium process may hold this profile (its own lock file says so)."""
    if sys.platform == "win32":
        lock = profile / "lockfile"
        if not lock.exists():
            return False
        try:
            with lock.open("ab"):
                return False
        except OSError:
            return True
    return (profile / "SingletonLock").is_symlink() or (profile / "SingletonLock").exists()


def trim_viewer_profile(
    data_root: Path,
    *,
    max_bytes: int = VIEWER_PROFILE_MAX_BYTES,
    in_use: Callable[[Path], bool] = profile_in_use,
) -> int:
    """Over its cap, delete the profile's regenerable Chromium cache folders, largest first,
    until it fits. Never while Chrome has the profile open; never anything outside the list.
    Returns the bytes freed."""
    profile = data_root / VIEWER_BROWSER_DIR
    try:
        if any(is_link(path.lstat()) for path in (data_root, profile.parent, profile)):
            return 0
    except OSError:
        return 0
    size = tree_bytes(profile)
    if size <= max_bytes or in_use(profile):
        return 0
    found: list[tuple[int, Path]] = []
    pending = [profile]
    while pending:
        try:
            with os.scandir(pending.pop()) as entries:
                for entry in entries:
                    try:
                        info = entry.stat(follow_symlinks=False)
                    except OSError:
                        continue
                    if is_link(info) or not stat.S_ISDIR(info.st_mode):
                        continue
                    path = Path(entry.path)
                    if entry.name.casefold() in REGENERABLE_DIRS:
                        found.append((tree_bytes(path), path))
                    else:
                        pending.append(path)
        except OSError:
            continue
    freed = 0
    for folder_bytes, path in sorted(found, key=lambda item: -item[0]):
        if size - freed <= max_bytes:
            break
        shutil.rmtree(path, onexc=_make_writable)
        if not path.exists():
            freed += folder_bytes
    _sizes.pop(str(profile), None)
    return freed


def _make_writable(function: Callable[[str], object], path: str, error: BaseException) -> None:
    try:
        os.chmod(path, stat.S_IWRITE)
        function(path)
    except OSError:
        pass
