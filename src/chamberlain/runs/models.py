"""Plain rows of the runs track."""

from dataclasses import dataclass
from enum import StrEnum

from chamberlain.limits import PRESYNC_MINUTES


class RunState(StrEnum):
    DUE = "due"
    RUNNING = "running"
    FINISHED = "finished"
    INCOMPLETE = "incomplete"
    MISSED = "missed"


class PassKind(StrEnum):
    MAIL = "mail"
    CALENDAR = "calendar"


@dataclass(frozen=True)
class ScheduleRow:
    name: str
    kind: PassKind
    at_local: str
    weekdays: frozenset[int]
    zone: str
    enabled: bool
    presync_minutes: int = PRESYNC_MINUTES
    """Minutes before its time that the tick syncs mail folders for this pass (0: not at all)."""
    created_at: str = ""
    """When the schedule was first recorded. A pass whose time on that day came before this is
    never recorded for that day: a mid-day switch must not invent missed passes."""
    paused: bool = False
    last_planned_at: str | None = None
    """The latest committed planner observation of this schedule while eligible."""


@dataclass(frozen=True)
class RunRow:
    handle: str
    schedule: str
    day: str
    state: RunState
    due_at: str
    started_at: str | None
    finished_at: str | None
    session: str | None
    report_day: str | None = None
    report_zone: str | None = None
    report_owner: str | None = None
    report_frozen_at: str | None = None
    report_kept_at: str | None = None

    @property
    def for_day(self) -> str:
        """The day whose report this run writes in."""
        return self.report_day or self.day


@dataclass(frozen=True)
class ReportUpdate:
    artifact: str
    updated_at: str
    session: str | None
    pass_run: str | None
