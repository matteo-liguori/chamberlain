"""Configuration of the CalDAV connector (iCloud and any standard server).

A source is bound to one calendar
collection. The password is never here: `credential` names it in the credential store.
"""

from typing import Literal

from pydantic import Field

from chamberlain.schema.base import Model


class CalDavBinding(Model):
    kind: Literal["caldav"] = "caldav"
    url: str = Field(min_length=8)
    """The calendar collection, for example `https://host/user/calendar/`."""
    username: str = Field(min_length=1)
    credential: str = Field(min_length=1)
    """The name of the password in the credential store."""
    address: str | None = Field(default=None, pattern=r"^[^@\s]+@[^@\s]+$")
    """The calendar user address invitations are sent from and answered as (iCloud: the
    Apple ID address). Without it, a username that is an address is used; with neither, the
    calendar declines invitations rather than guess."""


def credential_command(username: str) -> str:
    """What the owner types to save a new app-specific password."""
    return f"chamberlain setup icloud credential --apple-id {username}"


def relink_fix(username: str) -> str:
    """The one fix text for a CalDAV calendar whose password no longer works. There is no
    browser sign-in: the owner makes a new app-specific password and saves it."""
    return (
        "Ask the owner to make a new app-specific password at account.apple.com, then run "
        f"`{credential_command(username)}`."
    )
