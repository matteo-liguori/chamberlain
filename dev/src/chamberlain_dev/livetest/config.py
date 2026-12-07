"""The `live_test` section of `config/connections.yaml`.

Contract: docs/live-test.md and docs/configuration.md. Default: disabled, nothing listed.
Every model forbids unknown keys, so a typo or a pasted secret fails validation. The core's
profile skips this section; this package reads it from the same file.
"""

import json
from pathlib import Path
from typing import Any, Self

import yaml
from pydantic import Field, ValidationError, model_validator
from yaml.nodes import MappingNode

from chamberlain.connections import load as profile
from chamberlain.connections.model import Connections, ThunderbirdMailSource
from chamberlain.dataroot import refuse_inside_checkout
from chamberlain.schema.base import EmailAddress, Model, SourceId
from chamberlain.schema.errors import ChamberlainError, ErrorCode

ARRIVAL_WAIT_DEFAULT = 120


class LiveMailbox(Model):
    """One mailbox a live test may use."""

    address: EmailAddress
    """The address of this mailbox, owned by the person. Tests send only to owned addresses."""
    scratch_folder: str | None = Field(default=None, min_length=1)
    """Folder id or name for the file-and-back scenario. Default: the archive folder."""


class LiveCalendar(Model):
    """One calendar a live test may write to."""

    invitee_mail: SourceId | None = None
    """A `live_test` mailbox whose address is invited by the invitation scenarios."""
    invitee_calendar: SourceId | None = None
    """Optional: the invitee's own calendar, where the invitation should also appear and where
    the response is given. Without it only the mailbox is checked for the invitation."""


class LivePair(Model):
    """A cross-account send: `source` sends to the address of `to`."""

    source: SourceId
    to: SourceId


class LiveTestConfig(Model):
    enabled: bool = False
    mail: dict[SourceId, LiveMailbox] = Field(default_factory=dict)
    calendars: dict[SourceId, LiveCalendar] = Field(default_factory=dict)
    pairs: tuple[LivePair, ...] = ()
    approve_calendar_edits: bool = False
    """The owner's standing word that a run may change and delete the calendar events it made.

    Calendar update and delete are never covered by a standing grant, so each needs
    per-operation `agent_evidence`. When this is true the runner records evidence that cites
    this setting and the run id. `--approve-calendar-edits` does the same for one run."""
    arrival_wait_seconds: int = Field(default=ARRIVAL_WAIT_DEFAULT, ge=5, le=900)
    """How long a scenario waits for a sent message to arrive in a mailbox."""

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        for source in self.mail:
            if not source.startswith("mail:"):
                raise ValueError(f"{source}: live_test.mail names mail sources")
        for source in self.calendars:
            if not source.startswith("calendar:"):
                raise ValueError(f"{source}: live_test.calendars names calendar sources")
        addresses = [box.address for box in self.mail.values()]
        if len(set(addresses)) != len(addresses):
            raise ValueError("live_test.mail: each mailbox needs its own address")
        for pair in self.pairs:
            if pair.source == pair.to:
                raise ValueError(f"{pair.source}: a pair names two different mailboxes")
            for source in (pair.source, pair.to):
                if source not in self.mail:
                    raise ValueError(f"{source}: a pair names a mailbox not in live_test.mail")
        for source, calendar in self.calendars.items():
            if calendar.invitee_mail is not None and calendar.invitee_mail not in self.mail:
                raise ValueError(f"{source}: invitee_mail is not in live_test.mail")
            if calendar.invitee_calendar is not None and (
                calendar.invitee_calendar not in self.calendars
                or calendar.invitee_calendar == source
            ):
                raise ValueError(
                    f"{source}: invitee_calendar must be another calendar listed in "
                    "live_test.calendars"
                )
            if calendar.invitee_calendar is not None and calendar.invitee_mail is None:
                raise ValueError(f"{source}: invitee_calendar needs invitee_mail")
        if self.enabled and not self.mail and not self.calendars:
            raise ValueError("live_test is enabled but lists no mailbox or calendar")
        return self

    def owned_addresses(self) -> frozenset[str]:
        """The only addresses a live test may send to."""
        return frozenset(box.address for box in self.mail.values())

    def address_of(self, source: str) -> str:
        return self.mail[source].address


def parse_live_test(raw: object, connections: Connections) -> LiveTestConfig:
    """The `live_test` section, checked against the profile's sources."""
    try:
        config = LiveTestConfig.model_validate(raw if raw is not None else {})
    except ValidationError as error:
        first = error.errors()[0]
        field = ".".join(("live_test", *(str(part) for part in first["loc"])))
        raise ChamberlainError(
            ErrorCode.CONFIG_INVALID,
            f"The live_test section is not valid: {first['msg']}",
            field=field,
        ) from None
    for source_id, box in config.mail.items():
        source = connections.sources.get(source_id)
        if source is None:
            raise _invalid(f"live_test.mail: {source_id} is not a configured source")
        if isinstance(source, ThunderbirdMailSource) and source.mailbox.lower() != box.address:
            raise _invalid(
                f"live_test.mail: {source_id} is the mailbox {source.mailbox}, not {box.address}"
            )
    for source_id in config.calendars:
        if source_id not in connections.sources:
            raise _invalid(f"live_test.calendars: {source_id} is not a configured source")
    return config


def _invalid(message: str) -> ChamberlainError:
    return ChamberlainError(ErrorCode.CONFIG_INVALID, message)


def load_live_test(data_root: Path) -> tuple[LiveTestConfig, Connections]:
    """The live-test section and the profile it belongs to. Missing section: disabled."""
    connections = profile.load_connections(data_root)
    path = profile.profile_path(data_root)
    text = path.read_text(encoding="utf-8-sig") if path.is_file() else ""
    return live_test_in(text, connections), connections


def _insert_calendar(text: str, source: str) -> str:
    """Use YAML node positions to insert a mapping entry and preserve surrounding text."""
    top = yaml.compose(text, Loader=yaml.SafeLoader)  # pyright: ignore[reportUnknownMemberType]
    if not isinstance(top, MappingNode):
        raise _invalid("The connection profile must be a mapping.")
    keys = [json.dumps(source)]
    live = profile.yaml_member(top, "live_test")
    if live is None:
        keys[:0] = ["live_test", "calendars"]
        target = top
    else:
        calendars = profile.yaml_member(live, "calendars")
        if calendars is None:
            keys.insert(0, "calendars")
        target = live if calendars is None else calendars

    if target.flow_style:
        start = text.index("{", target.start_mark.index, target.end_mark.index) + 1
        entry = "{}"
        for key in reversed(keys):
            entry = f"{{{key}: {entry}}}"
        insert = entry[1:-1] + (", " if target.value else "")
    else:
        mark = target.value[0][0].start_mark
        start = mark.index - mark.column
        if text[start : mark.index].strip():
            raise _invalid("The calendar could not be added to this YAML layout.")
        newline = "\r\n" if "\r\n" in text else "\n"
        lines = [" " * (mark.column + depth * 2) + key + ":" for depth, key in enumerate(keys)]
        lines[-1] += " {}"
        insert = newline.join(lines) + newline
    return text[:start] + insert + text[start:]


def live_test_in(text: str, connections: Connections) -> LiveTestConfig:
    """The `live_test` section of the profile text."""
    raw: dict[str, Any] | None = yaml.safe_load(text)
    return parse_live_test(raw.get("live_test") if raw else None, connections)


def add_test_calendar(data_root: Path, source: str) -> bool:
    """Enroll an existing calendar. True when the file changed."""
    refuse_inside_checkout(data_root)
    path = profile.profile_path(data_root)
    before, text = profile.read_profile_bytes(path, missing_ok=False)
    connections = profile.parse_connections(yaml.safe_load(text))
    if not source.startswith("calendar:") or source not in connections.sources:
        raise _invalid("Choose a configured calendar source ID.")
    current = live_test_in(text, connections)
    if source in current.calendars:
        return False
    changed = _insert_calendar(text, source)
    after = live_test_in(changed, connections)
    if profile.parse_connections(
        yaml.safe_load(changed)
    ) != connections or after != current.model_copy(
        update={"calendars": {**current.calendars, source: LiveCalendar()}}
    ):
        raise _invalid("Adding the test calendar would also change other settings.")
    profile.replace_profile(path, before, changed)
    return True
