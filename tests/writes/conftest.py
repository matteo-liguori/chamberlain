"""Fixtures for the writes track: a store, the fake provider and the service doubles."""

from collections.abc import Iterator

import pytest

from support.write_rig import MAIL, OWNER, WriteRig, make_rig


@pytest.fixture
def rig() -> Iterator[WriteRig]:
    made = make_rig()
    yield made
    made.close()


@pytest.fixture
def own_mail(rig: WriteRig) -> None:
    """The mailbox's own address is known, as a configured source's is."""
    rig.own(MAIL, OWNER)
