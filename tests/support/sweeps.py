"""Stopping a sweep half way, through the hooks `sweep` takes."""

RULE_NAMES = (
    "sessions",
    "holds",
    "expiry",
    "evidence",
    "bytes",
    "records",
    "ephemeral",
    "orphans",
    "rotate",
    "viewer_profile",
    "budgets",
)
"""The sweeper's steps in order; `test_sweeper.py` checks them against a real sweep."""


class SweepCrash(Exception):
    """Raised from a hook to simulate the process dying mid-sweep."""
