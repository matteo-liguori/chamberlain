"""The viewer profile has its own cap, apart from the artifact budget."""

import subprocess
import sys
from pathlib import Path

import pytest
from memory_helpers import keep_text

from chamberlain.app.context import Context
from chamberlain.app.core import App
from chamberlain.app.wiring import app_handlers
from chamberlain.dataroot import VIEWER_BROWSER_DIR
from chamberlain.memory import disk, sweeper
from chamberlain.memory.artifacts import ArtifactService, Budgets
from chamberlain.memory.disk import tree_bytes, trim_viewer_profile, viewer_browser_bytes
from chamberlain.memory.sweeper import sweep
from chamberlain.schema.errors import ChamberlainError, ErrorCode
from chamberlain.schema.tools import DoctorResponse
from chamberlain.surface.viewer.views import storage


def test_the_viewer_profile_never_consumes_the_artifact_budget(ctx: Context, action: str) -> None:
    profile = ctx.data_root / VIEWER_BROWSER_DIR / "Default"
    (profile / "Cache").mkdir(parents=True)
    (profile / "Cache" / "cache-file").write_bytes(b"c" * 500)
    budgets = Budgets(per_card_bytes=100, total_bytes=8)
    store = ArtifactService(ctx.db, ctx.clock, ctx.data_root, budgets)
    keep_text(store, action, "four")
    assert not sweep(ctx, ctx.clock.now(), budgets=budgets).over_budget

    with pytest.raises(ChamberlainError) as caught:
        keep_text(store, action, "over the budget")
    assert caught.value.code is ErrorCode.STORAGE_OVER_BUDGET
    assert "stored items use 4 of 8 bytes" in caught.value.message

    app = App(ctx, app_handlers())
    reply = app.call("doctor", {"check": "storage", "metrics": True})
    assert isinstance(reply.data, DoctorResponse), reply.error
    [budget] = [check for check in reply.data.checks if check.id == "storage.budget"]
    assert "Stored items use 4 bytes" in budget.summary
    assert "profile uses 500 bytes" in budget.summary
    assert reply.data.metrics is not None
    assert reply.data.metrics.viewer_browser_bytes == 500
    assert reply.data.metrics.artifact_bytes == 4
    assert storage(ctx)["viewer_browser_bytes"] == 500


def _chromium_profile(root: Path) -> Path:
    profile = root / VIEWER_BROWSER_DIR
    for name, size in (
        ("Default/Cache", 400),
        ("Default/Service Worker/Code Cache", 300),
        ("component_crx_cache", 200),
        ("Safe Browsing", 100),
        ("Default/Local Storage", 50),
    ):
        (profile / name).mkdir(parents=True)
        (profile / name / "data").write_bytes(b"x" * size)
    (profile / "Default" / "Preferences").write_bytes(b"prefs")
    return profile


def test_an_oversized_profile_loses_only_its_regenerable_caches(tmp_path: Path) -> None:
    profile = _chromium_profile(tmp_path)
    assert trim_viewer_profile(tmp_path, max_bytes=2000, in_use=lambda _: False) == 0

    freed = trim_viewer_profile(tmp_path, max_bytes=100, in_use=lambda _: False)

    assert freed == 400 + 300 + 200 + 100
    remaining = {path.relative_to(profile).as_posix() for path in profile.rglob("*")}
    assert "Default/Local Storage/data" in remaining
    assert "Default/Preferences" in remaining
    assert not any("Cache" in name or "Safe Browsing" in name for name in remaining)


def test_a_profile_in_use_by_chrome_is_not_trimmed(tmp_path: Path) -> None:
    profile = _chromium_profile(tmp_path)
    assert trim_viewer_profile(tmp_path, max_bytes=1, in_use=lambda _: True) == 0
    assert (profile / "Default" / "Cache" / "data").is_file()


def test_the_sweeper_trims_an_oversized_idle_profile(
    ctx: Context, monkeypatch: pytest.MonkeyPatch
) -> None:
    profile = _chromium_profile(ctx.data_root)
    monkeypatch.setattr(sweeper, "VIEWER_PROFILE_MAX_BYTES", 300)
    monkeypatch.setattr(disk, "profile_in_use", lambda _: False)
    monkeypatch.setattr(disk, "_clock", lambda: 0.0)
    sweep(ctx, ctx.clock.now())
    assert not (profile / "Default" / "Cache").exists()
    assert (profile / "Default" / "Local Storage" / "data").is_file()


def test_profile_sizes_are_reused_for_a_minute(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    now = [100.0]
    monkeypatch.setattr(disk, "_clock", lambda: now[0])
    profile = tmp_path / VIEWER_BROWSER_DIR
    profile.mkdir(parents=True)
    (profile / "a").write_bytes(b"12345")
    assert viewer_browser_bytes(tmp_path) == 5
    (profile / "b").write_bytes(b"123")
    assert viewer_browser_bytes(tmp_path) == 5
    now[0] += 61
    assert viewer_browser_bytes(tmp_path) == 8


def _directory_link(link: Path, target: Path) -> None:
    if sys.platform == "win32":
        result = subprocess.run(
            ["cmd", "/c", "mklink", "/J", str(link), str(target)],
            capture_output=True,
            check=False,
        )
        assert result.returncode == 0, result.stderr
    else:
        link.symlink_to(target, target_is_directory=True)


def test_size_scan_skips_viewer_profile_links_and_redirected_run(tmp_path: Path) -> None:
    outside = tmp_path / "other"
    outside_profile = outside / "viewer-browser"
    outside_profile.mkdir(parents=True)
    (outside_profile / "cache-file").write_bytes(b"outside storage")

    root = tmp_path / "data"
    profile = root / VIEWER_BROWSER_DIR
    profile.mkdir(parents=True)
    (profile / "Cookies").write_bytes(b"private")
    _directory_link(profile / "Linked", outside_profile)
    assert viewer_browser_bytes(root) == len(b"private")
    assert tree_bytes(root) == len(b"private")

    redirected = tmp_path / "redirected"
    redirected.mkdir()
    _directory_link(redirected / "run", outside)
    assert viewer_browser_bytes(redirected) == 0
