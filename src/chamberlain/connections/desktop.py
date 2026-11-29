"""Start the desktop client for scheduled collection of configured daily sources."""

import logging
from collections.abc import Callable
from datetime import datetime
from pathlib import Path

from chamberlain.connections.load import load_connections
from chamberlain.connectors.thunderbird.update import (
    Desktop,
    SystemDesktop,
    closed_on_purpose,
    control,
)
from chamberlain.ports.clock import SystemClock
from chamberlain.schema.safelog import log_failure

log = logging.getLogger("chamberlain.connections")
_CLOCK = SystemClock()
_THUNDERBIRD = frozenset({"thunderbird", "thunderbird_contacts", "owl"})


def ensure_thunderbird(
    root: Path,
    *,
    rehearsal: bool,
    desktop: Desktop | None = None,
    now: Callable[[], datetime] = _CLOCK.now,
) -> None:
    """A scheduled operator tick can start the tray app. Failure leaves the tick usable.

    Not while Thunderbird was closed on purpose (`thunderbird close`, an add-on update) in the
    last 12 hours, unless `thunderbird start` has cleared that since.
    """
    if rehearsal or closed_on_purpose(root / "run", now()):
        return
    profile = load_connections(root)
    if not any(
        source.enabled and not source.test_only and source.kind in _THUNDERBIRD
        for source in profile.sources.values()
    ):
        return
    try:
        control("start", desktop or SystemDesktop())
    except Exception:
        log_failure(log, "could not start Thunderbird for a scheduled tick")
