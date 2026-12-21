"""What needs the owner (D1), and what a standing permission may cover. Pure: no clock, store or
connector.

`OWNER_RULES` is read top to bottom and the first row that fits wins. A send, a calendar change
that tells someone other than the owner, and an outside action need the owner's approval in the
viewer, or a standing permission that covers them. Everything else the agent may do. The rows read
`REACH` in `domain/intents.py`, so a write kind missing there fits no row and needs the owner. Known
recipients play no part: they only mark a held draft "New recipient" in the viewer.

`docs/permissions.md` shows `markdown()` between its `permission-table` markers; paste it in when
the rows change.
"""

from collections.abc import Callable
from dataclasses import dataclass

from chamberlain.domain.canonical import content_hash
from chamberlain.domain.grants import Requirement, StandingScope
from chamberlain.domain.intents import (
    REACH,
    CalendarCreate,
    CalendarRespond,
    CalendarUpdate,
    IntentKind,
    MailMarkRead,
    MailMove,
    MailSend,
    MailTrash,
    OutsideAction,
    OutsideCategory,
    Reach,
    WriteIntent,
)

HARNESS_TOKEN_FIELDS = ("message_id", "uid")
"""Tokens the harness assigns at reservation; left out of the hash."""


def intent_hash(intent: WriteIntent) -> str:
    """The content hash an approval binds to, without the harness-assigned tokens."""
    blank = {name: None for name in HARNESS_TOKEN_FIELDS if name in type(intent).model_fields}
    return content_hash(intent.model_copy(update=blank))


def recipients_of(intent: WriteIntent) -> frozenset[str]:
    """Every address the write names (to, cc, bcc; event guests; an invitation's organiser)."""
    match intent:
        case MailSend():
            return frozenset((*intent.to, *intent.cc, *intent.bcc))
        case CalendarCreate() | CalendarUpdate():
            return frozenset(intent.event.attendees)
        case CalendarRespond():
            return frozenset() if intent.organiser is None else frozenset({intent.organiser})
        case _:
            return frozenset()


@dataclass(frozen=True)
class Facts:
    intent: WriteIntent
    guests: frozenset[str] = frozenset()
    """Guests already on the event an update or delete acts on (they are told of it)."""
    owner: frozenset[str] = frozenset()
    """The owner's own addresses."""

    @property
    def reach(self) -> Reach | None:
        return REACH.get(self.intent.kind)

    def tells_others(self) -> bool:
        """A calendar write the provider tells someone other than the owner about."""
        if self.reach is not Reach.GUESTS:
            return False
        told = recipients_of(self.intent) | self.guests
        return bool({a.lower() for a in told} - self.owner)


@dataclass(frozen=True)
class Rule:
    situation: str
    owner: bool
    applies: Callable[[Facts], bool]


OWNER_RULES: tuple[Rule, ...] = (
    Rule("Sending mail, to anyone", True, lambda f: f.reach is Reach.OTHERS),
    Rule(
        "A calendar change that tells someone else: an invitation, an answer to one, or "
        "changing or cancelling an event that has guests",
        True,
        Facts.tells_others,
    ),
    Rule(
        "Acting outside Chamberlain's tools for you: a form, a portal, a website "
        "(payments and accepting terms stay with you)",
        True,
        lambda f: f.reach is Reach.AS_OWNER,
    ),
    Rule(
        "Everything else: drafts, filing, trash, mark read, your own calendar events",
        False,
        lambda f: f.reach is not None,
    ),
)


def requirement(facts: Facts) -> Requirement:
    """`human_confirmation` when the first row that fits needs the owner, else `none`. A kind
    no row fits needs the owner."""
    owner = next((rule.owner for rule in OWNER_RULES if rule.applies(facts)), True)
    return Requirement.HUMAN_CONFIRMATION if owner else Requirement.NONE


# --- what a standing permission may cover ------------------------------------------------


@dataclass(frozen=True)
class Cover:
    kinds: tuple[IntentKind, ...]
    covers: str
    exact_recipients: bool = False
    """Reaches people: only addresses the scope lists exactly count."""
    domains: bool = False
    """Reaches people: a listed domain also counts."""
    never: bool = False
    """No standing permission covers it (it acts on an event the scope cannot see)."""
    folders: bool = False


STANDING: tuple[Cover, ...] = (
    Cover(
        (IntentKind.MAIL_SEND,),
        "Exact addresses or whole domains, and a daily limit",
        exact_recipients=True,
        domains=True,
    ),
    Cover(
        (IntentKind.CALENDAR_CREATE, IntentKind.CALENDAR_RESPOND),
        "Exact addresses only, never a domain",
        exact_recipients=True,
    ),
    Cover(
        (IntentKind.CALENDAR_UPDATE, IntentKind.CALENDAR_DELETE),
        "Never covered",
        never=True,
    ),
    Cover(
        (IntentKind.MAIL_MOVE, IntentKind.MAIL_TRASH),
        "Named folders, alongside a send (alone it needs no permission)",
        folders=True,
    ),
    Cover(
        (IntentKind.OUTSIDE_ACTION,),
        "One place and the kinds of action named, including credentials for portal sign-in. "
        "Confirmed submits, payments and terms stay with you",
    ),
    Cover(
        (
            IntentKind.MAIL_MARK_READ,
            IntentKind.MAIL_DRAFT_SAVE,
            IntentKind.MAIL_DRAFT_UPDATE,
            IntentKind.MAIL_DRAFT_DISCARD,
        ),
        "The account and the kind of write, alongside a send (alone it needs no permission)",
    ),
)


def cover_for(kind: IntentKind) -> Cover:
    return next(c for c in STANDING if kind in c.kinds)


REACHES_PEOPLE = frozenset(
    kind for kind, reach in REACH.items() if reach is not Reach.NO_ONE and not cover_for(kind).never
)
"""The kinds a standing permission is worth asking for: the rest need no one or are never
covered (D1)."""


def _domain(address: str) -> str:
    return address.rsplit("@", 1)[-1].lower()


def scope_mismatch(scope: StandingScope, intent: WriteIntent, card: str | None) -> bool:
    """True when the scope does not cover the intent. Exact fields only, never fuzzy."""
    if not scope.covers(intent.source) or IntentKind(intent.kind) not in scope.intent_kinds:
        return True
    if scope.card is not None and scope.card != card:
        return True
    if scope.calendar is not None and scope.calendar != intent.source:
        return True
    if isinstance(intent, OutsideAction):
        return (
            intent.category is OutsideCategory.FORM_SUBMIT_CONFIRMED  # the owner's, each time
            or scope.where is None
            or scope.where.strip().lower() != intent.where.strip().lower()
            or scope.categories is None
            or intent.category not in scope.categories
        )
    if isinstance(intent, CalendarRespond) and intent.organiser is None:
        return True
    cover = cover_for(IntentKind(intent.kind))
    if cover.never:
        return True
    addresses = recipients_of(intent)
    if addresses:
        covered = scope.recipients
        if cover.domains:
            covered = covered | {a for a in addresses if _domain(a) in scope.recipient_domains}
        if not addresses <= covered:
            return True
    if cover.folders:
        if isinstance(intent, MailMove):
            return intent.to_folder not in scope.folders or (
                intent.mark_read and not scope.allow_mark_read
            )
        if isinstance(intent, MailTrash):
            return intent.from_folder is None or intent.from_folder not in scope.folders
        return True  # A table entry requiring a folder must supply a known folder rule.
    return isinstance(intent, MailMarkRead) and not scope.allow_mark_read


def narrowness(scope: StandingScope) -> tuple[int, int, int]:
    """Smaller sorts first: the narrowest covering standing permission wins; of two that are
    otherwise alike, the one covering fewer sources."""
    return (
        len(scope.intent_kinds),
        len(scope.recipients) + 100 * len(scope.recipient_domains),
        len(scope.all_sources()),
    )


# --- the text the docs and the viewer show ------------------------------------------------

NEVER_AND_SEVERAL = (
    "One standing permission can cover several calendars, or several mailboxes, with one click. "
    "Using a credential to sign in to read documents requires a matching standing permission. "
    "Paying and accepting terms stay with you."
)


def markdown() -> str:
    """The tables as the docs show them (between the permission-table markers)."""
    needs = {True: "Your approval in the viewer, or a standing permission", False: "Nothing"}
    lines = ["| When | What it takes |", "| --- | --- |"]
    lines += ["| Any standing permission | Your click in the viewer |"]
    lines += [f"| {r.situation} | {needs[r.owner]} |" for r in OWNER_RULES]
    lines += ["", "| A standing permission for | May cover |", "| --- | --- |"]
    lines += [f"| {', '.join(f'`{k.value}`' for k in c.kinds)} | {c.covers} |" for c in STANDING]
    lines += ["", NEVER_AND_SEVERAL]
    return "\n".join(lines)


def click_reason() -> str:
    """Why a click is needed, for the viewer: every row that asks for the owner."""
    return "; ".join(r.situation for r in OWNER_RULES if r.owner)
