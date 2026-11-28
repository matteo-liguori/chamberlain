"""The viewer profile is measured under the same budget as stored artifacts."""

import subprocess
import sys
from pathlib import Path

import pytest
from memory_helpers import keep_text

from chamberlain.app.context import Context
from chamberlain.app.core import App
from chamberlain.app.wiring import app_handlers
from chamberlain.dataroot import VIEWER_BROWSER_DIR
from chamberlain.memory.artifacts import ArtifactService, Budgets
from chamberlain.memory.disk import tree_bytes, viewer_browser_bytes
from chamberlain.memory.sweeper import sweep
from chamberlain.schema.errors import ChamberlainError, ErrorCode
from chamberlain.schema.tools import DoctorResponse
from chamberlain.store.schema import get_state
from chamberlain.surface.viewer.views import storage


def test_profile_counts_toward_the_same_budget_for_keep_and_sweep(
    ctx: Context, action: str
) -> None:
    profile = ctx.data_root / VIEWER_BROWSER_DIR / "Default"
    cache = profile / "Cache" / "cache-file"
    cache.parent.mkdir(parents=True)
    cache.write_bytes(b"cached bytes")
    preferences = profile / "Preferences"
    preferences.write_bytes(b"profile state")
    size = len(b"cached bytesprofile state")
    budgets = Budgets(per_card_bytes=100, total_bytes=size + 4)
    store = ArtifactService(ctx.db, ctx.clock, ctx.data_root, budgets)
    keep_text(store, action, "four")

    with pytest.raises(ChamberlainError) as caught:
        keep_text(store, action, "over")
    assert caught.value.code is ErrorCode.STORAGE_OVER_BUDGET
    assert not sweep(ctx, ctx.clock.now(), budgets=budgets).over_budget

    cache.write_bytes(b"larger cache!")
    grown = len(b"larger cache!profile state")
    report = sweep(ctx, ctx.clock.now(), budgets=budgets)
    assert report.over_budget
    assert get_state(ctx.db, "memory.over_budget") == f"total:{grown + 4}/{budgets.total_bytes}"

    app = App(ctx, app_handlers())
    reply = app.call("doctor", {"check": "storage", "metrics": True})
    assert isinstance(reply.data, DoctorResponse), reply.error
    [budget] = [check for check in reply.data.checks if check.id == "storage.budget"]
    assert budget.status == "fail"
    assert f"{grown} bytes" in budget.summary
    metrics = reply.data.metrics
    assert metrics is not None
    assert metrics.viewer_browser_bytes == grown
    assert metrics.artifact_bytes == 4
    assert metrics.data_root_bytes >= grown + 4
    assert storage(ctx)["viewer_browser_bytes"] == grown
    assert cache.read_bytes() == b"larger cache!"
    assert preferences.read_bytes() == b"profile state"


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
