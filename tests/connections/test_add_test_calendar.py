"""`add-test-calendar`: enrolling a calendar edits the profile in place and nothing else."""

import io
import json
from codecs import BOM_UTF8
from pathlib import Path
from typing import Any

import pytest
from conn_support import full_profile, write_profile

from chamberlain.surface import cli
from chamberlain_dev.livetest.config import load_live_test


def run_cli(*argv: str) -> tuple[int, dict[str, Any]]:
    out = io.StringIO()
    code = cli.main(list(argv), out)
    return code, json.loads(out.getvalue())


@pytest.mark.parametrize(
    ("before_section", "after_section"),
    [
        ("", 'live_test:\n  calendars:\n    "calendar:work": {}\n'),
        (
            "live_test: {enabled: false, calendars: {}} # preserve this comment\n",
            'live_test: {enabled: false, calendars: {"calendar:work": {}}} '
            "# preserve this comment\n",
        ),
        (
            "live_test:\n  enabled: false\n  calendars:\n    calendar:primary: {} # keep\n",
            "live_test:\n  enabled: false\n  calendars:\n"
            '    "calendar:work": {}\n    calendar:primary: {} # keep\n',
        ),
    ],
)
def test_add_test_calendar_preserves_yaml(
    data_root: Path, before_section: str, after_section: str
) -> None:
    profile = write_profile(data_root, full_profile())
    sources = profile.read_text(encoding="utf-8")
    comment = "# Connection profile\n"
    original = BOM_UTF8 + (comment + before_section + sources).replace("\n", "\r\n").encode()
    profile.write_bytes(original)
    command = ("--data", str(data_root), "add-test-calendar", "calendar:work")

    code, reply = run_cli(*command)

    assert code == cli.EXIT_OK
    assert reply["changed"] is True
    expected = BOM_UTF8 + (comment + after_section + sources).replace("\n", "\r\n").encode()
    assert profile.read_bytes() == expected
    live = load_live_test(data_root)[0]
    assert "calendar:work" in live.calendars
    assert live.enabled is False
    assert live.approve_calendar_edits is False

    assert run_cli(*command) == (
        cli.EXIT_OK,
        {"ok": True, "source": "calendar:work", "changed": False},
    )
    assert profile.read_bytes() == expected
    assert sorted(profile.parent.iterdir()) == [profile]


@pytest.mark.parametrize("source", ["mail:work", "calendar:missing", "calendar:work"])
def test_add_test_calendar_refuses_unknown_sources_or_invalid_profiles(
    data_root: Path, source: str
) -> None:
    document = full_profile()
    if source == "calendar:work":
        document["timezone"] = "Nowhere/None"
    profile = write_profile(data_root, document)
    original = profile.read_bytes()

    code, reply = run_cli("--data", str(data_root), "add-test-calendar", source)

    assert code == cli.EXIT_FAILED
    assert reply["error"]["code"] == "config.invalid"
    assert profile.read_bytes() == original
    assert list(profile.parent.iterdir()) == [profile]
