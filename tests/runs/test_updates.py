"""The tag checker (`update.available`)."""

import subprocess
from typing import Any

import pytest
from runs_rig import Rig

from chamberlain.runs.repo import update_tag
from chamberlain.runs.updates import (
    check_for_update,
    git_tag_lister,
    newest_after,
    parse_installed,
    parse_tag,
)
from chamberlain.wiring.app import run_tick


def live(rig: Rig, kind: str) -> list[Any]:
    return rig.rows("SELECT * FROM events WHERE kind = ? AND state IN ('new', 'delivered')", kind)


def test_tags_are_ordered_by_release_and_only_well_and_1_related_checks(
    rig: Rig,
) -> None:
    # tags_are_ordered_by_release_and_only_well_formed_ones_count
    assert parse_tag("chamberlain/v2.0.0-alpha.1") < parse_tag("chamberlain/v2.0.0")  # type: ignore[operator]
    assert parse_tag("chamberlain/v2.0.0-rc.1") < parse_tag("chamberlain/v2.0.0")  # type: ignore[operator]
    assert parse_tag("other/v2.0.0") is None
    assert parse_tag("chamberlain/v2.0") is None
    assert parse_installed("2.0.0a0") == (2, 0, 0, 0, 0)
    tags = ["chamberlain/v1.0.0", "chamberlain/v2.0.0-alpha.1", "chamberlain/v2.1.0", "junk"]
    assert newest_after(tags, "2.0.0a0") == "chamberlain/v2.1.0"
    assert newest_after(tags, "2.1.0") is None
    assert newest_after([], "2.0.0a0") is None

    # the_checker_asks_once_a_day_records_a_tag_and_raises_the_event
    asked: list[int] = []

    def lister() -> list[str]:
        asked.append(1)
        return ["chamberlain/v9.0.0"]

    assert check_for_update(rig.ctx, lister) == "chamberlain/v9.0.0"
    assert check_for_update(rig.ctx, lister) == "chamberlain/v9.0.0"
    assert len(asked) == 1
    run_tick(rig.app)
    assert [e["summary"] for e in live(rig, "update.available")] == [
        "A newer release, chamberlain/v9.0.0, is available. Offer to tell the user."
    ]
    rig.clock.advance(hours=25)
    assert check_for_update(rig.ctx, lambda: []) is None
    run_tick(rig.app)
    assert live(rig, "update.available") == []
    assert update_tag(rig.ctx.db) is None


def test_a_failing_lister_keeps_the_earlier_answer_and_and_1_related_checks(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    # a_failing_lister_keeps_the_earlier_answer_and_retries_in_an_hour
    check_for_update(rig.ctx, lambda: ["chamberlain/v9.0.0"])
    rig.clock.advance(hours=25)

    def broken() -> list[str]:
        raise OSError("offline")

    assert check_for_update(rig.ctx, broken) == "chamberlain/v9.0.0"
    calls: list[int] = []
    rig.clock.advance(minutes=30)
    check_for_update(rig.ctx, lambda: calls.append(1) or [])
    assert calls == []
    rig.clock.advance(minutes=31)
    assert check_for_update(rig.ctx, lambda: calls.append(1) or []) is None
    assert calls == [1]

    # the_git_lister_reads_remote_tags_only
    seen: list[list[str]] = []

    def fake_run(command: list[str], **_: Any) -> subprocess.CompletedProcess[str]:
        seen.append(command)
        lines = ["aa", "bb", "cc"]
        names = ["chamberlain/v1.0.0", "chamberlain/v1.0.0^{}", "x"]
        out = chr(10).join(
            f"{sha}{chr(9)}refs/tags/{name}" for sha, name in zip(lines, names, strict=True)
        )
        return subprocess.CompletedProcess(command, 0, out, "")

    monkeypatch.setattr(subprocess, "run", fake_run)
    assert git_tag_lister("origin")() == ["chamberlain/v1.0.0", "x"]
    assert seen == [["git", "ls-remote", "--tags", "origin"]]


def test_no_tick_checks_for_updates_unless_a_lister_is_given(rig: Rig) -> None:
    run_tick(rig.app)
    rig.clock.advance(hours=48)
    run_tick(rig.app)
    assert update_tag(rig.ctx.db) is None
    assert rig.rows("SELECT * FROM system_state WHERE key = 'runs.update_checked_at'") == []
