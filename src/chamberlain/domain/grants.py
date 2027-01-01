"""Grant kinds, states and the standing scope."""

from datetime import UTC, datetime
from enum import StrEnum
from typing import Any, Self, cast

from pydantic import Field, model_validator
from pydantic.json_schema import SkipJsonSchema

from chamberlain.domain.intents import SENDS, IntentKind
from chamberlain.limits import GRANT_SUMMARY_MAX, GRANT_TITLE_MAX, OUTSIDE_PROMPT_MAX
from chamberlain.schema.base import (
    OUTSIDE_SOURCE,
    CardHandle,
    EmailAddress,
    Model,
    SourceId,
    WriteSourceId,
)


class GrantKind(StrEnum):
    ONE_OFF = "one_off"
    STANDING = "standing"


class GrantState(StrEnum):
    PROPOSED = "proposed"
    ACTIVE = "active"
    """Old rows only: the monthly review is gone (D9). It authorises nothing and can be revoked."""
    SPENT = "spent"
    REVOKED = "revoked"
    EXPIRED = "expired"
    DECLINED = "declined"
    LAPSED = "lapsed"


_G = GrantState

GRANT_TRANSITIONS: dict[GrantState, frozenset[GrantState]] = {
    _G.PROPOSED: frozenset({_G.ACTIVE, _G.DECLINED, _G.LAPSED}),
    _G.ACTIVE: frozenset({_G.SPENT, _G.REVOKED, _G.EXPIRED}),
    _G.SPENT: frozenset(),
    _G.REVOKED: frozenset(),
    _G.EXPIRED: frozenset(),
    _G.DECLINED: frozenset(),
    _G.LAPSED: frozenset(),
}


# Old rows may still say `agent_evidence` (the retired tier, D1): they read as human_confirmation.
class Requirement(StrEnum):
    """What a write needs: nothing, or the owner."""

    NONE = "none"
    HUMAN_CONFIRMATION = "human_confirmation"


# Old rows may also say `agent_evidence`: such a grant authorises nothing (D1).
class ConfirmedVia(StrEnum):
    HUMAN_VIEWER = "human_viewer"
    IMPORT = "import"


_OLD_CATEGORY_WORDS = {
    "form_fill": "filling in a form (not sending it)",
    "form_submit": "sending a form",
    "form_submit_confirmed": "sending, only after the owner confirms each time",
    "portal_read": "signing in to read something",
    "download": "downloading a document",
    "other": "something else",
}
"""The kinds of action a permission confirmed before the prompt named, as its owner read them."""
_CREDENTIAL_WORDS_FROM = datetime(2026, 12, 21, 3, tzinfo=UTC)
_CREDENTIAL_WORDS = "signing in to read documents, including entering a credential"
"""What `portal_read` said to an owner who confirmed it from then on, and to nobody before."""


class StandingScope(Model):
    """What a standing grant covers. Matching is exact-field, never fuzzy (W-22)."""

    source: WriteSourceId
    sources: frozenset[SourceId] | None = None
    """Every source the grant covers, when it covers several of one role (G-26). Left out for one
    source, so a single-source scope reads and hashes as it always did. `source` is the first
    member in sorted order."""
    intent_kinds: frozenset[IntentKind] = Field(min_length=1)
    title: str = Field(min_length=1, max_length=GRANT_TITLE_MAX)
    summary: str = Field(default="", max_length=GRANT_SUMMARY_MAX)
    recipients: frozenset[EmailAddress] = frozenset()
    recipient_domains: frozenset[str] = frozenset()
    folders: frozenset[str] = frozenset()
    calendar: SourceId | None = None
    allow_mark_read: bool = False
    allow_repeat: bool = False
    allow_duplicate: bool = False
    """Let a send through the duplicate scan of `prepare` (board R3)."""
    card: CardHandle | None = None
    max_per_day: int | None = Field(default=None, ge=1, le=500)
    prompt: str | None = Field(default=None, min_length=1, max_length=OUTSIDE_PROMPT_MAX)
    """Work outside Chamberlain: the owner's instruction, given to the agent word for word."""
    where: SkipJsonSchema[str | None] = None
    categories: SkipJsonSchema[frozenset[str] | None] = None
    """`where` and `categories` are only read: outside permissions confirmed before the prompt."""

    @model_validator(mode="before")
    @classmethod
    def _one_form_of_sources(cls, data: object) -> object:
        """The same set of sources always gives the same scope: `source` is its first member."""
        if not isinstance(data, dict):
            return data
        given = cast(dict[str, Any], data)
        listed = given.get("sources")
        if not listed:
            return given
        members: set[Any] = {*listed, *([given["source"]] if given.get("source") else [])}
        if not all(isinstance(item, str) for item in members):
            return given
        return {
            **given,
            "source": min(members),
            "sources": frozenset(members) if len(members) > 1 else None,
        }

    @property
    def outside(self) -> bool:
        return IntentKind.OUTSIDE_ACTION in self.intent_kinds

    def outside_prompt(self, granted_at: datetime | None = None) -> str | None:
        """The instruction of a permission for work outside Chamberlain; None for any other. One
        confirmed before the prompt reads as it did to its owner at `granted_at`, never wider."""
        if self.prompt is not None or self.where is None:
            return self.prompt
        words = dict(_OLD_CATEGORY_WORDS)
        if granted_at is not None and granted_at >= _CREDENTIAL_WORDS_FROM:
            words["portal_read"] = _CREDENTIAL_WORDS
        kinds = ", ".join(sorted(words.get(c, c) for c in self.categories or ()))
        parts = [f"Where: {self.where}", f"Kinds of action: {kinds}", f"Allows: {self.summary}"]
        if self.max_per_day is not None:
            parts.append(f"At most {self.max_per_day} a day")
        return "\n".join(parts)

    def all_sources(self) -> frozenset[str]:
        return self.sources or frozenset({self.source})

    def covers(self, source: str) -> bool:
        """True when this scope is for `source` (matched per intent by the intent's own source)."""
        return source in self.all_sources()

    @model_validator(mode="after")
    def _outside_or_not(self) -> Self:
        if self.sources is not None:
            if len({s.partition(":")[0] for s in self.sources}) != 1:
                raise ValueError("one grant covers sources of one kind only (G-26)")
            if self.calendar is not None:
                raise ValueError("a grant for several sources cannot also name one calendar")
        if not self.outside:
            if self.source == OUTSIDE_SOURCE or self.prompt or self.where or self.categories:
                raise ValueError("only a permission for outside work has a prompt")
            return self
        if (
            self.intent_kinds != frozenset({IntentKind.OUTSIDE_ACTION})
            or self.source != OUTSIDE_SOURCE
        ):
            raise ValueError("a permission for outside work holds nothing else")
        if (
            self.sources is not None
            or self.recipients
            or self.recipient_domains
            or self.folders
            or self.calendar
            or self.allow_mark_read
        ):
            raise ValueError("a permission for outside work has no sources, recipients or folders")
        if self.prompt is None:
            if not (self.where and self.categories):
                raise ValueError("a permission for outside work has a prompt")
        elif (
            not self.prompt.strip()
            or self.where
            or self.categories
            or self.summary
            or self.max_per_day
        ):
            raise ValueError("a permission for outside work is a title and a prompt")
        return self

    @model_validator(mode="after")
    def _no_wildcards(self) -> Self:
        if self.intent_kinds & SENDS:
            if not (self.recipients or self.recipient_domains):
                raise ValueError("a standing send scope names recipients or domains (G-1)")
            if self.max_per_day is None:
                raise ValueError("a standing send scope sets max_per_day (G-1)")
        return self
