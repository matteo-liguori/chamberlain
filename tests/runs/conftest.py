"""Fixtures for the runs tests.

The clock starts on a Monday, 2026-01-05 06:00 UTC. Attention's wrong-day guard reads the
operating system's zone for legacy sessions without a profile zone. Tests use UTC for that
fallback and keep explicit zones.
"""

import sys
from collections.abc import Iterator
from datetime import UTC
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))

from runs_rig import Rig

from chamberlain.attention import sessions
from chamberlain.runs.template import private_path


@pytest.fixture(autouse=True)
def utc_guard(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        sessions, "_local_day", lambda moment, zone=None: moment.astimezone(zone or UTC).date()
    )


@pytest.fixture
def rig(tmp_path: Path) -> Iterator[Rig]:
    made = Rig(tmp_path / "data")
    try:
        yield made
    finally:
        made.app.close()


@pytest.fixture
def legacy_report_layout(rig: Rig) -> None:
    path = private_path(rig.ctx.data_root)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        "version: 1\n"
        "slots:\n"
        "  - {id: access_problems, by: harness, heading: Access problems, style: red}\n"
        "  - {id: important_appointments, by: harness, heading: Important appointments}\n"
        "  - {id: email_and_tasks, by: agent, heading: Email and tasks}\n"
        "  - {id: permission_reviews, by: harness, heading: Permission reviews}\n"
        "  - {id: verification, by: harness, heading: Verification}\n",
        encoding="utf-8",
    )
