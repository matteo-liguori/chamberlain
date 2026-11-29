"""A slow Codex Desktop start is waited for, not mistaken for a missing Desktop."""

import pytest

from chamberlain.surface.agent import codex
from chamberlain.surface.agent.codex import APP_START_WAIT, CodexAdapter


class Slow(CodexAdapter):
    def __init__(self, appears_after: float) -> None:
        super().__init__()
        self.appears_after = appears_after
        self.waited = 0.0

    def app_running(self) -> bool:
        return self.waited >= self.appears_after

    def start_app(self) -> None:
        return None


def test_a_desktop_that_takes_fifteen_seconds_to_start_is_found(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    adapter = Slow(15)
    monkeypatch.setattr(
        codex.time, "sleep", lambda seconds: setattr(adapter, "waited", adapter.waited + seconds)
    )
    assert adapter.ensure_app() is True
    assert APP_START_WAIT >= 20


def test_a_desktop_that_never_starts_is_given_up_on_after_the_wait(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    adapter = Slow(10_000)
    monkeypatch.setattr(
        codex.time, "sleep", lambda seconds: setattr(adapter, "waited", adapter.waited + seconds)
    )
    assert adapter.ensure_app() is False
    assert adapter.waited == APP_START_WAIT
