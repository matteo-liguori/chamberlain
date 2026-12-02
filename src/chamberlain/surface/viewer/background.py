"""Running a viewer job in a worker thread, so the single serving thread never waits on it."""

from collections.abc import Callable
from threading import Thread

Spawn = Callable[[Callable[[], None]], None]
"""Starts a job; tests pass one that runs it inline."""


def in_background(name: str) -> Spawn:
    """A `Spawn` that runs each job in its own daemon thread called `name`."""

    def spawn(work: Callable[[], None]) -> None:
        Thread(target=work, name=name, daemon=True).start()

    return spawn
