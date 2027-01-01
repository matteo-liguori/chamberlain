"""The private connection profile: which sources exist and how each is bound.

`<data root>/config/connections.yaml`
is a versioned Pydantic model. It names bindings (account, folder and calendar ids) and
credential names, never a secret: every model forbids unknown keys, so a pasted password
fails validation instead of being stored.
"""

from typing import Annotated, Any, Literal, Self

from pydantic import ConfigDict, Field, model_validator

from chamberlain.agents import DEFAULT_AGENT, AgentId
from chamberlain.cleanup.rules import CleanupConfig
from chamberlain.connectors.caldav.config import CalDavBinding
from chamberlain.connectors.google_calendar.config import GoogleBinding
from chamberlain.connectors.thunderbird.calendar import OwlBinding
from chamberlain.connectors.thunderbird.contacts import ContactsBinding
from chamberlain.connectors.thunderbird.mail_reads import ThunderbirdBinding
from chamberlain.domain.read_state import ReadStateConfig
from chamberlain.limits import (
    CARD_ARTIFACT_BYTES,
    CLOCK_TIME_PATTERN,
    DELIVERY_CHECK_SECONDS,
    MAIL_FRESH_MINUTES,
    MAIL_SYNC_SECONDS,
    PRESYNC_MAX_MINUTES,
    PRESYNC_MINUTES,
    SCHEDULE_NAME_PATTERN,
    SENDS_PER_HOUR,
    TICK_MAX_MINUTES,
    TICK_MINUTES,
    TOTAL_ARTIFACT_BYTES,
)
from chamberlain.schema.base import Model, Role, SourceId

PROFILE_VERSION = 1


class _Source(Model):
    label: str = Field(default="", max_length=80)
    enabled: bool = True
    """A disabled source stays in the file (and the `sources` table) but gets no connector."""
    commitments: bool = True
    """Calendars only: the owner's own commitments. A calendar kept for information (a family or
    shared calendar) sets this false: it is read and reported, but its events never count as a
    clash (A-26)."""
    test_only: bool = False
    """Only the live test uses this source; daily operation skips it."""


class ThunderbirdMailSource(ThunderbirdBinding, _Source):
    """A mailbox bound to its Thunderbird account and exact folders."""


class ThunderbirdContactsSource(ContactsBinding, _Source):
    pass


class OwlCalendarSource(OwlBinding, _Source):
    """The Microsoft 365 calendar reached through Thunderbird with Owl."""


class GoogleCalendarSource(GoogleBinding, _Source):
    pass


class CalDavSource(CalDavBinding, _Source):
    pass


SourceConfig = Annotated[
    ThunderbirdMailSource
    | ThunderbirdContactsSource
    | OwlCalendarSource
    | GoogleCalendarSource
    | CalDavSource,
    Field(discriminator="kind"),
]

KINDS: dict[str, tuple[Role, str]] = {
    "thunderbird": ("mail", "thunderbird"),
    "thunderbird_contacts": ("contacts", "thunderbird"),
    "owl": ("calendar", "thunderbird"),
    "google": ("calendar", "google_calendar"),
    "caldav": ("calendar", "caldav"),
}
"""Each source kind's role and the connector that serves it."""


class WritePolicyConfig(Model):
    """The hourly send cap. It may only tighten."""

    sends_per_hour: int = Field(default=SENDS_PER_HOUR, ge=1, le=SENDS_PER_HOUR)

    @model_validator(mode="before")
    @classmethod
    def _drop_retired_tiers(cls, data: Any) -> Any:
        """`send_known` and `other` set the retired "word in chat" tier (D1): a profile that
        still has them loads. (`grants` and `authorised_senders` are ignored top-level keys.)"""
        if isinstance(data, dict):
            data = {k: v for k, v in data.items() if k not in ("send_known", "other")}  # pyright: ignore[reportUnknownVariableType]
        return data


class BudgetsConfig(Model):
    """Per-card artifact and shared storage byte limits (M-27)."""

    per_card_bytes: int = Field(default=CARD_ARTIFACT_BYTES, ge=1)
    total_bytes: int = Field(default=TOTAL_ARTIFACT_BYTES, ge=1)


class ScheduleConfig(Model):
    """One pass the person wants, applied to the schedule record at every start."""

    name: str = Field(pattern=SCHEDULE_NAME_PATTERN)
    kind: Literal["mail", "calendar"]
    at: str = Field(pattern=CLOCK_TIME_PATTERN)
    zone: str | None = None
    """Defaults to the profile's `timezone`."""
    weekdays: tuple[int, ...] = Field(default=(1, 2, 3, 4, 5, 6, 7), min_length=1)
    enabled: bool = True
    presync_minutes: int = Field(default=PRESYNC_MINUTES, ge=0, le=PRESYNC_MAX_MINUTES)
    """Minutes before the pass that the tick syncs mail folders, so the pass finds them fresh.
    0 turns it off. Keep it at least as long as the time between two ticks."""


class MailSyncConfig(Model):
    """How the harness keeps Thunderbird's mail folders fresh."""

    fresh_minutes: float = Field(default=MAIL_FRESH_MINUTES, gt=0, le=1440)
    """A folder last synced longer ago than this is synced again when the scan or the agent
    is about to read it."""
    time_limit_seconds: float = Field(default=MAIL_SYNC_SECONDS, ge=10, le=3600)
    """One sync of one source gives up after this long and goes on with the folders that
    finished."""
    delivery_check: bool = True
    """When the normal freshness check says a mailbox is `stale`, send a marked message from the
    mailbox to itself and see whether it arrives (needs the owner's standing grant)."""
    delivery_check_seconds: float = Field(default=DELIVERY_CHECK_SECONDS, ge=10, le=600)
    """How long the delivery check waits for its message to arrive."""


class UpdatesConfig(Model):
    """The daily check for a newer tag. Off unless enabled; it only reads tag names."""

    enabled: bool = False
    remote: str = Field(default="origin", min_length=1)


class ViewerConfig(Model):
    """The local viewer (`chamberlain viewer`)."""

    open_on_start: bool = False
    """Open the viewer in the owner's browser whenever an agent session starts (a scheduled pass,
    a follow-up or a chat). One viewer is reused; it keeps running after the session ends."""
    voice: Literal["local", "browser"] | None = None
    """Where dictation turns speech into text; None until the owner chooses it in the viewer."""
    theme: Literal["system", "light", "dark"] | None = None
    """The viewer's colour theme; None follows the system. Written by the viewer's Theme switch."""
    reading_speed: Literal["slow", "normal", "fast"] | None = None
    """How fast the report is read aloud; None is normal. Written by the viewer's Speed choice."""
    read_aloud: Literal["cori", "server"] | None = None
    """Which voice reads the report; None is the built-in Cori. Written by the viewer's Voice
    choice; `server` is the speech server named below."""
    read_aloud_server: str | None = None
    """An external voice: the owner's own tool, a speech server on this computer (loopback only).
    Chamberlain only sends text to it on this computer. Only the owner edits it."""
    read_aloud_model: str | None = None
    read_aloud_voice: str | None = None
    """The `model` and `voice` names that server expects; None sends `tts-1` and `alloy`."""
    tailnet_name: str | None = Field(
        default=None, pattern=r"^[a-z0-9]([a-z0-9-]*[a-z0-9])?(\.[a-z0-9]([a-z0-9-]*[a-z0-9])?)+$"
    )
    """The PC's name on the owner's Tailscale network (`pc.example-tailnet.ts.net`). Set, the viewer
    also answers to that name for paired devices, on a fixed port, behind `tailscale serve`.
    None is off. Only the owner edits it (docs/configuration.md)."""
    tailnet_port: int = Field(default=18615, ge=1024, le=65535)
    """The port a viewer with the tailnet on listens on (loopback only), the one `tailscale serve`
    forwards to. Change it only if the PC refuses to bind this one (Windows reserves some
    ranges)."""

    @model_validator(mode="before")
    @classmethod
    def _drop_retired_toast(cls, data: Any) -> Any:
        """`notify_owner_on_pass` (a Windows toast) is gone; a profile that still has it loads."""
        if isinstance(data, dict):
            data = {k: v for k, v in data.items() if k != "notify_owner_on_pass"}  # pyright: ignore[reportUnknownVariableType]
        return data


class TickConfig(Model):
    """How often the operating system runs `chamberlain tick` between passes (`schedule install`).

    Each scheduled pass also gets one tick `presync_minutes` before it, so the agent starts on
    freshly synced mail whatever this interval is."""

    every_minutes: int = Field(default=TICK_MINUTES, ge=1, le=TICK_MAX_MINUTES)
    dispatch_passes: bool = False
    """Opt into local Desktop dispatch after pausing the Codex Chamberlain automations."""
    agent: AgentId = DEFAULT_AGENT
    """Which agent runs the passes (`chamberlain agent`). `claude` always dispatches from the tick:
    Claude has no automations of its own to hand the passes to."""

    @property
    def dispatches(self) -> bool:
        return self.dispatch_passes or self.agent == "claude"


class ReviewConfig(Model):
    """The harness watching how the agent works outside it (docs/review.md). On by default."""

    enabled: bool = True
    new_patterns: int = Field(default=5, ge=1, le=500)
    """A review is raised once this many new ways of working outside the tools were logged..."""
    min_days: int = Field(default=3, ge=0, le=365)
    """...but not sooner than this many days after the last review..."""
    max_days: int = Field(default=60, ge=1, le=365)
    """...and after this many days even for fewer, if anything new was logged at all."""


class Connections(Model):
    model_config = ConfigDict(extra="ignore", frozen=True)
    """Unknown top-level sections load untouched: other packages keep their own (`live_test`)."""

    version: Literal[1] = PROFILE_VERSION
    timezone: str = "UTC"
    write_policy: WritePolicyConfig = WritePolicyConfig()
    budgets: BudgetsConfig = BudgetsConfig()
    bridge_dir: str | None = None
    """Where the Thunderbird bridge keeps its runtime file; default `<data root>/bridge`."""
    schedules: tuple[ScheduleConfig, ...] = ()
    mail_sync: MailSyncConfig = MailSyncConfig()
    read_state: ReadStateConfig = ReadStateConfig()
    cleanup: CleanupConfig = CleanupConfig()
    """Old mail the owner's rules move to Trash (`chamberlain cleanup`). None by default."""
    updates: UpdatesConfig = UpdatesConfig()
    review: ReviewConfig = ReviewConfig()
    tick: TickConfig = TickConfig()
    viewer: ViewerConfig = ViewerConfig()
    sources: dict[SourceId, SourceConfig] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _role_matches_kind(self) -> Self:
        for source_id, source in self.sources.items():
            role = source_id.partition(":")[0]
            if KINDS[source.kind][0] != role:
                raise ValueError(f"{source_id}: a {source.kind} source cannot be a {role} source")
        return self

    def of_kind[S: _Source](self, model: type[S]) -> dict[str, S]:
        """Enabled sources of one kind, by id."""
        return {
            source_id: source
            for source_id, source in self.sources.items()
            if isinstance(source, model) and source.enabled
        }
