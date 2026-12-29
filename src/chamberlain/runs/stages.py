"""The stages of a scheduled pass and the prompts that carry them.

A pass is split into a few short turns
in the day chat so a mid-size model keeps each one in mind. The harness decides the split from what
it can check in the store (`runs/staging.py`); this module holds the vocabulary: which event
kinds belong to which stage, what each stage is for, and the prompt pieces. Kinds are the event
kinds of `domain/events.py`.
"""

import json
from collections import Counter
from dataclasses import asdict, dataclass
from typing import Final, get_args

from chamberlain.domain.events import EventKind
from chamberlain.schema.tools import StageName

STAGES: Final[tuple[StageName, ...]] = get_args(StageName)
REPORT: Final[StageName] = "report"


@dataclass(frozen=True)
class _Stage:
    kinds: tuple[str, ...]
    """The kinds of work item the stage takes."""
    goal: str


_STAGE: Final[dict[StageName, _Stage]] = {
    "cards": _Stage(
        (
            EventKind.CARD_REVIEW_DUE,
            EventKind.CARD_ROTATION_DUE,
            EventKind.ACTION_DUE,
            EventKind.REMINDER_DUE,
            EventKind.OWNER_ACTION_ANSWERED,
            EventKind.GRANT_NEEDED,
        ),
        (
            "Work the follow-up cards first. Open each item and its card, finish or reschedule due "
            "actions, act on reminders, read the owner's answers and notes and carry them out, and "
            "hand permissions that need a decision to the owner. Give every item a disposition: "
            "done, handed to the owner, or set aside with a reason."
        ),
    ),
    "mail": _Stage(
        (
            EventKind.MAIL_NEW_UNMATCHED,
            EventKind.SEND_MISSING,
            EventKind.OPERATION_UNCERTAIN,
        ),
        (
            "Triage the new mail with the cards fresh in mind. List it, open only what you need, "
            "link each message to its card or file it, and record a decision for every "
            "message. Check that sent mail and uncertain operations really happened before "
            "acting, and never send twice."
        ),
    ),
    "calendar": _Stage(
        (
            EventKind.CALENDAR_CONFLICT,
            EventKind.CALENDAR_LABEL_NEEDED,
        ),
        (
            "Check the calendar. Open both events of each conflict before deciding, and give every "
            "upcoming event that needs one its colour category."
        ),
    ),
    "maintenance": _Stage(
        (
            EventKind.STORAGE_OVER_BUDGET,
            EventKind.STORAGE_ORPHANS,
            EventKind.UPDATE_AVAILABLE,
            EventKind.HARNESS_REVIEW,
            EventKind.GRANT_TIDY_DUE,
        ),
        (
            "Housekeeping. Read each notice, do what it says and keep it out of the report unless "
            "the owner has to act."
        ),
    ),
    "report": _Stage(
        (
            EventKind.REPORT_DUE,
            EventKind.SCHEDULE_PASS_DUE,
            EventKind.SOURCE_STALE,
            EventKind.SOURCE_SIGN_IN_NEEDED,
        ),
        (
            "Last: deal with source problems and anything left over from earlier stages, "
            "then write the report. Open the report item, follow the owner's writing guide "
            "and keep the complete report under the run."
        ),
    ),
}
STAGE_OF: Final[dict[str, StageName]] = {
    kind: stage for stage, spec in _STAGE.items() for kind in spec.kinds
}

BOOKKEEPING: Final = frozenset({EventKind.SCHEDULE_PASS_DUE, EventKind.REPORT_DUE})
"""The pass's own events: never counted as work and never asked about as undecided."""
UPKEEP: Final = frozenset({EventKind.CARD_ROTATION_DUE, EventKind.CALENDAR_LABEL_NEEDED})
"""Upkeep work: raised only when a scheduled pass starts, never worth waking an agent for. The plan
counts the rotation from the store (`runs/staging.py`) and the calendar stage always runs, so these
events are never counted as open work and leftovers never keep a pass from going quiet."""
CALENDAR_CHECK: Final = "events this week to check for a category"

OWNER_GROUP: Final[dict[StageName, str]] = {
    "mail": "mail",
    "calendar": "calendar",
    "report": "report",
}
"""The owner's own rules (`attention/owner_rules.py`, `where`) that arrive when a stage begins.
Cards and maintenance have none of their own; the `start` group arrives with `start`."""

_LABELS: Final[dict[str, tuple[str, str]]] = {
    "mail.new_unmatched": ("new email", "new emails"),
    "send.missing": ("sent mail to check", "sent mails to check"),
    "operation.uncertain": ("uncertain operation", "uncertain operations"),
    "card.review_due": ("card review", "card reviews"),
    "card.rotation_due": ("card to look over", "cards to look over"),
    "action.due": ("action due", "actions due"),
    "reminder.due": ("reminder due", "reminders due"),
    "owner.action_answered": ("owner answer", "owner answers"),
    "grant.needed": ("permission to decide", "permissions to decide"),
    "calendar.conflict": ("calendar conflict", "calendar conflicts"),
    "calendar.label_needed": ("event to label", "events to label"),
    "storage.over_budget": ("storage warning", "storage warnings"),
    "storage.orphans": ("storage clean-up", "storage clean-ups"),
    "update.available": ("update notice", "update notices"),
    "harness.review": ("harness review", "harness reviews"),
    "grant.tidy_due": ("permission tidy-up", "permission tidy-ups"),
    "source.stale": ("source problem", "source problems"),
    "source.sign_in_needed": ("sign-in problem", "sign-in problems"),
}


def stage_of(kind: str) -> StageName:
    """The stage of an event kind; one nobody placed falls back to the report stage."""
    return STAGE_OF.get(kind, REPORT)


def stage_index(stage: str) -> int:
    return [*STAGES].index(stage)  # type: ignore[arg-type]


def kind_name(kind: str) -> str:
    """The plain name of one item of an event kind."""
    return _LABELS.get(kind, ("item", "items"))[0]


def found_text(counts: Counter[str]) -> str:
    """`3 new emails, 2 reminders due`: what the harness found, by kind, most first."""
    parts: list[str] = []
    for kind, n in sorted(counts.items(), key=lambda kv: (-kv[1], kv[0])):
        one, many = _LABELS.get(kind, ("item", "items"))
        parts.append(f"{n} {one if n == 1 else many}")
    return ", ".join(parts)


@dataclass(frozen=True)
class Entry:
    """One turn of the plan. A heavy mail stage is several entries, `part` of `parts`."""

    stage: StageName
    found: str
    part: int = 1
    parts: int = 1
    mail_total: int = 0
    """For a mail entry: the messages waiting when the plan was made."""

    @property
    def key(self) -> str:
        return self.stage if self.parts == 1 else f"{self.stage}:{self.part}"


@dataclass(frozen=True)
class Plan:
    """The ordered turns of one pass. `inline` means they are all worked in one turn."""

    entries: tuple[Entry, ...]
    inline: bool

    def dumps(self) -> str:
        return json.dumps({"inline": self.inline, "entries": [asdict(e) for e in self.entries]})

    @staticmethod
    def loads(text: str) -> "Plan":
        raw = json.loads(text)
        return Plan(tuple(Entry(**e) for e in raw["entries"]), bool(raw["inline"]))

    @staticmethod
    def open_ended() -> "Plan":
        """The plan of a session that was given none: every stage, in one turn."""
        return Plan(tuple(Entry(stage, "") for stage in STAGES), True)

    @property
    def planned(self) -> bool:
        return any(e.found for e in self.entries)

    def named(self, stage: str) -> list[Entry]:
        return [e for e in self.entries if e.stage == stage]

    def number(self, entry: Entry) -> int:
        return self.entries.index(entry) + 1

    def after(self, entry: Entry) -> Entry | None:
        at = self.entries.index(entry) + 1
        return self.entries[at] if at < len(self.entries) else None

    @property
    def queued_turns(self) -> int:
        return 1 if self.inline else len(self.entries)


def build_plan(
    counts: dict[StageName, Counter[str]],
    *,
    small: int,
    batch: int,
    inline: bool,
    upkeep: Counter[str] | None = None,
) -> Plan:
    """One entry per stage with work and the report last. `counts` has the open items by kind per
    stage, with new mail counted as messages. A total of `small` or fewer is a single turn.

    `upkeep` is the rotation the pass will be given (kind -> number of cards). It brings the cards
    stage in and the calendar stage always runs (labels are found only at `start`), but neither
    counts towards `small`: only real work makes a pass several turns."""
    mail_messages = counts["mail"]["mail.new_unmatched"]
    sizes = {stage: sum(counts[stage].values()) for stage in STAGES}
    inline = inline or sum(sizes.values()) <= small
    extra = {stage: Counter[str]() for stage in STAGES}
    extra["cards"].update(upkeep or {})
    entries: list[Entry] = []
    for stage in STAGES:
        if stage not in (REPORT, "calendar") and not sizes[stage] and not extra[stage]:
            continue
        found = found_text(counts[stage] + extra[stage])
        if stage == "calendar":
            found = f"{found}, and {CALENDAR_CHECK}" if found else CALENDAR_CHECK
        found = found or "nothing else; write the report"
        if stage == "mail" and not inline and mail_messages > batch:
            parts = -(-mail_messages // batch)
            entries += [
                Entry(stage, found, part, parts, mail_messages) for part in range(1, parts + 1)
            ]
        else:
            entries.append(Entry(stage, found, mail_total=mail_messages if stage == "mail" else 0))
    return Plan(tuple(entries), inline)


def _title(entry: Entry) -> str:
    if entry.parts == 1:
        return entry.stage
    return f"{entry.stage}, part {entry.part} of {entry.parts}"


def _goal(entry: Entry, batch: int) -> str:
    goal = _STAGE[entry.stage].goal
    if entry.parts > 1:
        goal += (
            f" This turn is part {entry.part} of {entry.parts}: decide about {batch} of the oldest "
            "waiting messages; the later parts take the rest."
        )
    return goal


def _how(entry: Entry, plan: Plan) -> str:
    work = (
        f'call `next` with stage "{entry.stage}" and your session, work what it offers and list '
        "what you have dealt with under handled, until it says the stage is complete."
    )
    if plan.inline:
        return f"{work} Then go on to the next stage."
    if plan.after(entry) is None:
        return f"{work} Then keep the report under the run, and stop."
    return f"{work} Then end your turn: the next stage is already queued."


def first_prompt(opening: str, plan: Plan, batch: int) -> str:
    """The opening (title and `start`) and the first stage, or every stage for an inline plan."""
    if plan.inline:
        lines = [
            f"Stage {i} of {len(plan.entries)}: {_title(e)}. Found: {e.found}. {_goal(e, batch)}"
            for i, e in enumerate(plan.entries, 1)
        ]
        return (
            f"{opening}This pass has {len(plan.entries)} stages, worked in order in this one turn. "
            + " ".join(lines)
            + " Once `start` has answered, work each stage by calling `next` with its name as "
            "stage and your session; when `next` says the stage is complete, go on to the next "
            "one. Keep the report under the run in the last stage. Use Google Chrome for any "
            "browsing. Stop when done."
        )
    entry = plan.entries[0]
    return (
        f"{opening}Stage 1 of {len(plan.entries)}: {_title(entry)}. Found: {entry.found}. "
        f"{_goal(entry, batch)} Once `start` has answered, {_how(entry, plan)} "
        "Use Google Chrome for any browsing."
    )


def later_prompt(plan: Plan, index: int, dispatch_token: str, batch: int) -> str:
    """A queued later stage. It never calls `start`; the session is the one `start` returned in
    the first turn, or the harness finds it from the dispatch code."""
    entry = plan.entries[index]
    how = _how(entry, plan)
    return (
        f"Stage {index + 1} of {len(plan.entries)}: {_title(entry)}. Found: {entry.found}. "
        f"This is the same pass: do not call `start` again. {_goal(entry, batch)} "
        f"{how[0].upper()}{how[1:]} Use the session `start` returned in the first turn of this "
        f'pass; if you no longer have it, give scheduled_dispatch "{dispatch_token}" instead of '
        "session and Chamberlain finds it. Use Google Chrome for any browsing."
    )


def prompts(opening: str, plan: Plan, dispatch_token: str, batch: int) -> list[str]:
    """Every prompt of the pass, in the order they are queued."""
    first = first_prompt(opening, plan, batch)
    if plan.inline:
        return [first]
    later = (later_prompt(plan, i, dispatch_token, batch) for i in range(1, len(plan.entries)))
    return [first, *later]


def completion_note(entry: Entry, plan: Plan) -> str:
    """What `next` says when a stage has nothing more to offer."""
    nxt = plan.after(entry)
    done = f"Stage {plan.number(entry)} of {len(plan.entries)} ({_title(entry)}) is complete."
    if not plan.planned:
        return (
            f"{done} Go on to the next stage your instructions name, or finish if it was the last."
        )
    if nxt is None:
        return f"{done} It was the last: keep the report under the run if you have not, then stop."
    if plan.inline:
        return f'{done} Go on to stage {plan.number(nxt)} ("{nxt.stage}") now.'
    return (
        f"{done} End your turn now: stage {plan.number(nxt)} ({_title(nxt)}) is already queued. "
        "Do not call start again."
    )
