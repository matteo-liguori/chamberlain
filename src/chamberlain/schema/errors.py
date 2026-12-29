"""The error taxonomy: categories, the closed code list and the one exception."""

from enum import StrEnum
from typing import Final, NamedTuple, Self

from pydantic import Field, JsonValue, model_validator

from chamberlain.limits import FIX_MAX
from chamberlain.schema.base import Model


class ErrorCategory(StrEnum):
    INVALID_REQUEST = "invalid_request"
    NOT_CONFIGURED = "not_configured"
    UNSUPPORTED = "unsupported"
    NOT_AUTHORISED = "not_authorised"
    CONFLICT = "conflict"
    UNAVAILABLE = "unavailable"
    UNCERTAIN = "uncertain"
    INTERNAL = "internal"


class ErrorCode(StrEnum):
    # invalid_request
    REQUEST_INVALID = "request.invalid"
    REQUEST_UNKNOWN_TOOL = "request.unknown_tool"
    REQUEST_UNKNOWN_HANDLE = "request.unknown_handle"
    REQUEST_WRONG_KIND = "request.wrong_kind"
    REQUEST_BAD_CURSOR = "request.bad_cursor"
    REQUEST_TOO_LARGE = "request.too_large"
    CARD_OVER_CAP = "card.over_cap"
    EVIDENCE_OVER_CAP = "evidence.over_cap"
    NOTE_OVER_CAP = "note.over_cap"
    ARTIFACT_NO_OWNER = "artifact.no_owner"
    ARTIFACT_OWNER_ENDED = "artifact.owner_ended"
    ARTIFACT_HASH_MISMATCH = "artifact.hash_mismatch"
    STORAGE_OVER_BUDGET = "storage.over_budget"
    # not_configured
    SOURCE_NOT_CONFIGURED = "source.not_configured"
    SESSION_REQUIRED = "session.required"
    SESSION_STALE = "session.stale"
    CONFIG_INVALID = "config.invalid"
    # unsupported
    CAPABILITY_UNSUPPORTED = "capability.unsupported"
    TOOL_NOT_IMPLEMENTED = "tool.not_implemented"
    # not_authorised
    GRANT_REQUIRED = "grant.required"
    GRANT_NOT_ACTIVE = "grant.not_active"
    GRANT_SCOPE_MISMATCH = "grant.scope_mismatch"
    GRANT_CONTENT_MISMATCH = "grant.content_mismatch"
    GRANT_LIMIT_REACHED = "grant.limit_reached"
    # conflict
    CARD_VERSION_CONFLICT = "card.version_conflict"
    OPERATION_ALREADY_SETTLED = "operation.already_settled"
    REMOTE_CHANGED = "remote.changed"
    REMOTE_AMBIGUOUS = "remote.ambiguous"
    ARTIFACT_EXPIRED = "artifact.expired"
    CURSOR_EXPIRED = "cursor.expired"
    # unavailable
    SOURCE_UNAVAILABLE = "source.unavailable"
    SOURCE_SIGN_IN_NEEDED = "source.sign_in_needed"
    SOURCE_BUSY = "source.busy"
    SOURCE_STALE = "source.stale"
    # uncertain
    OPERATION_UNCERTAIN = "operation.uncertain"
    OPERATION_NEEDS_RECONCILE = "operation.needs_reconcile"
    # internal
    INTERNAL_UNEXPECTED = "internal.unexpected"
    REPLY_TOO_LARGE = "reply.too_large"
    STORE_MIGRATION_FAILED = "store.migration_failed"


class ErrorSpec(NamedTuple):
    category: ErrorCategory
    retryable: bool
    fix: str


_C = ErrorCategory
_E = ErrorCode

_RETRYABLE = frozenset({_E.SOURCE_UNAVAILABLE, _E.SOURCE_BUSY, _E.SOURCE_STALE})


def _group(category: ErrorCategory, fixes: dict[ErrorCode, str]) -> dict[ErrorCode, ErrorSpec]:
    return {code: ErrorSpec(category, code in _RETRYABLE, fix) for code, fix in fixes.items()}


_WORDS = {
    _E.GRANT_REQUIRED: "This write has no approval yet.",
    _E.GRANT_NOT_ACTIVE: "The permission for this write is not active.",
    _E.GRANT_SCOPE_MISMATCH: "No permission covers this write as it stands.",
    _E.GRANT_CONTENT_MISMATCH: "The write differs from what was approved.",
    _E.GRANT_LIMIT_REACHED: "A permission limit was reached.",
}
"""Plain messages for the errors that name nothing else; the rest say what is wrong where raised."""

ERROR_TABLE: dict[ErrorCode, ErrorSpec] = {
    **_group(
        _C.INVALID_REQUEST,
        {
            _E.REQUEST_INVALID: "Correct the named field; see the example.",
            _E.REQUEST_UNKNOWN_TOOL: "Use one of the twelve listed tools.",
            _E.REQUEST_UNKNOWN_HANDLE: "Use a handle from a recent reply; find it again if needed.",
            _E.REQUEST_WRONG_KIND: "Pass a handle of the kind this field expects.",
            _E.REQUEST_BAD_CURSOR: "Repeat the original call without a cursor.",
            _E.REQUEST_TOO_LARGE: "Send less in one call; store large content with keep.",
            _E.CARD_OVER_CAP: "Shorten the named field to its limit; keep current facts only.",
            _E.EVIDENCE_OVER_CAP: "State the fact briefly; store long content as an artifact.",
            _E.NOTE_OVER_CAP: "Shorten the note, or replace an older note on this action.",
            _E.ARTIFACT_NO_OWNER: "Name an open action, operation or session as the owner.",
            _E.ARTIFACT_OWNER_ENDED: "That owner has finished; name a live owner.",
            _E.ARTIFACT_HASH_MISMATCH: "The stored content changed; fetch or keep it again.",
            _E.STORAGE_OVER_BUDGET: "Forget the largest items you no longer need, then retry.",
        },
    ),
    **_group(
        _C.NOT_CONFIGURED,
        {
            _E.SOURCE_NOT_CONFIGURED: "Tell the user this source is not set up.",
            _E.SESSION_REQUIRED: (
                "Pass the `session` that `start` returned; a new turn does not remember it. "
                "If you have none, call `start` first."
            ),
            _E.SESSION_STALE: "Stop. This scheduled run belongs to an earlier day.",
            _E.CONFIG_INVALID: "Tell the user the configuration needs correcting; run doctor.",
        },
    ),
    **_group(
        _C.UNSUPPORTED,
        {
            _E.CAPABILITY_UNSUPPORTED: (
                "No enabled source can do this. Tell the user; do not improvise."
            ),
            _E.TOOL_NOT_IMPLEMENTED: "This tool is not built yet. Tell the user.",
        },
    ),
    **_group(
        _C.NOT_AUTHORISED,
        {
            _E.GRANT_REQUIRED: "It waits for the owner's approval in the viewer. Tell them.",
            _E.GRANT_NOT_ACTIVE: "That permission is not active. Propose again if still wanted.",
            _E.GRANT_SCOPE_MISMATCH: (
                "No permission covers this write (its card, recipients or kind differ). "
                "Propose it again for the owner to approve, or tell them."
            ),
            _E.GRANT_CONTENT_MISMATCH: (
                "The content differs from what was approved. Propose the new one."
            ),
            _E.GRANT_LIMIT_REACHED: "A limit was reached. Tell the user; do not work around it.",
        },
    ),
    **_group(
        _C.CONFLICT,
        {
            _E.CARD_VERSION_CONFLICT: (
                "Open the card again and reapply your change to the current version."
            ),
            _E.OPERATION_ALREADY_SETTLED: "This operation is finished. Open it to see the outcome.",
            _E.REMOTE_CHANGED: "The item changed at the source. Read it again, then decide.",
            _E.REMOTE_AMBIGUOUS: (
                "More than one item matches. Find the exact one and use its handle."
            ),
            _E.ARTIFACT_EXPIRED: "That stored item has expired. Fetch it again if still needed.",
            _E.CURSOR_EXPIRED: "Repeat the original call without a cursor.",
        },
    ),
    **_group(
        _C.UNAVAILABLE,
        {
            _E.SOURCE_UNAVAILABLE: (
                "Nothing was changed. Try again later; tell the user if it persists."
            ),
            _E.SOURCE_SIGN_IN_NEEDED: (
                "Nothing was changed. Ask the user to sign in to this source."
            ),
            _E.SOURCE_BUSY: "Nothing was changed. Try again shortly.",
            _E.SOURCE_STALE: "The source is not up to date. Say coverage is incomplete.",
        },
    ),
    **_group(
        _C.UNCERTAIN,
        {
            _E.OPERATION_UNCERTAIN: "This may have happened. Do not repeat it. Call reconcile.",
            _E.OPERATION_NEEDS_RECONCILE: (
                "An earlier attempt is unsettled. Call reconcile; never resend."
            ),
        },
    ),
    **_group(
        _C.INTERNAL,
        {
            _E.INTERNAL_UNEXPECTED: "A harness fault. Tell the user and run doctor.",
            _E.REPLY_TOO_LARGE: "A harness fault. Ask for less at once and tell the user.",
            _E.STORE_MIGRATION_FAILED: (
                "The database could not be upgraded. Tell the user; nothing was lost."
            ),
        },
    ),
}


class ErrorInfo(Model):
    """The `error` field of the reply envelope."""

    code: ErrorCode
    category: ErrorCategory
    retryable: bool
    may_have_happened: bool
    message: str = Field(max_length=FIX_MAX)
    fix: str = Field(min_length=1, max_length=FIX_MAX)
    field: str | None = None
    example: dict[str, JsonValue] | None = None

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        if self.category is not ERROR_TABLE[self.code].category:
            raise ValueError(f"{self.code} belongs to {ERROR_TABLE[self.code].category}")
        if self.may_have_happened != (self.category is ErrorCategory.UNCERTAIN):
            raise ValueError("may_have_happened is true exactly for the uncertain category (E-11)")
        if self.may_have_happened and self.retryable:
            raise ValueError("an error that may have happened is never retryable (E-12)")
        return self


class ChamberlainError(Exception):
    """The one exception for every condition an agent can meet (E-14).

    `detail` is for the log only and never reaches a reply (E-15).
    """

    def __init__(
        self,
        code: ErrorCode,
        message: str = "",
        *,
        fix: str | None = None,
        field: str | None = None,
        example: dict[str, JsonValue] | None = None,
        retryable: bool | None = None,
        detail: str = "",
    ) -> None:
        spec = ERROR_TABLE[code]
        self.code = code
        self.category = spec.category
        self.message = message or _WORDS.get(code, code.value)
        self.fix = fix or spec.fix
        self.field = field
        self.example = example
        self.may_have_happened = spec.category is ErrorCategory.UNCERTAIN
        self.retryable = False if self.may_have_happened else _or(retryable, spec.retryable)
        self.detail = detail
        super().__init__(f"{code.value}: {self.message}")

    def to_info(self) -> ErrorInfo:
        return ErrorInfo(
            code=self.code,
            category=self.category,
            retryable=self.retryable,
            may_have_happened=self.may_have_happened,
            message=self.message[:FIX_MAX],
            fix=self.fix[:FIX_MAX],
            field=self.field,
            example=self.example,
        )


def _or(value: bool | None, default: bool) -> bool:
    return default if value is None else value


# --- refusals raised in more than one package ---------------------------------------------------

INVITATIONS_UNSUPPORTED: Final = "invitations-not-supported"
RECURRENCE_UNSUPPORTED: Final = "recurrence-not-supported"


def bad_cursor() -> ChamberlainError:
    return ChamberlainError(ErrorCode.REQUEST_BAD_CURSOR, "That cursor is not valid.")


def too_many_recipients() -> ChamberlainError:
    return ChamberlainError(ErrorCode.REQUEST_TOO_LARGE, "Too many recipients.")


def no_invitations(fix: str | None = None) -> ChamberlainError:
    """The clean refusal of a write that would reach other people, for a calendar that cannot."""
    return ChamberlainError(
        ErrorCode.CAPABILITY_UNSUPPORTED,
        "This calendar cannot send or answer invitations.",
        fix=fix,
        detail=INVITATIONS_UNSUPPORTED,
    )
