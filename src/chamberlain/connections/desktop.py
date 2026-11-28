"""Start the desktop client for scheduled collection of configured daily sources."""

import logging
from pathlib import Path

from chamberlain.connections.load import load_connections
from chamberlain.connectors.thunderbird.update import Desktop, SystemDesktop, control
from chamberlain.schema.safelog import log_failure

log = logging.getLogger("chamberlain.connections")
_THUNDERBIRD = frozenset({"thunderbird", "thunderbird_contacts", "owl"})


def ensure_thunderbird(root: Path, *, rehearsal: bool, desktop: Desktop | None = None) -> None:
    """A scheduled operator tick can start the tray app. Failure leaves the tick usable."""
    if rehearsal:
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
