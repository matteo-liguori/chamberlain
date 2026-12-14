"""Small shared pieces of the viewer's pages, and the unsettled writes the Timeline shows."""

from datetime import date, datetime
from typing import Any

from chamberlain.app.context import Context
from chamberlain.domain.operations import OperationState, recheck_text
from chamberlain.domain.timefmt import ts
from chamberlain.schema.errors import ChamberlainError, ErrorCode
from chamberlain.writes import repo as writes_repo
from chamberlain.writes.models import OperationRow
from chamberlain.writes.render import describe_intent


def pick(row: object, *names: str) -> dict[str, Any]:
    """The named attributes of a row, as a JSON-ready dict."""
    return {name: getattr(row, name) for name in names}


def _iso(moment: datetime | None) -> str | None:
    return None if moment is None else ts(moment)


def uncertain(ctx: Context) -> dict[str, Any]:
    """Operations that may or may not have happened: what each was, when, and how to check."""
    found: list[dict[str, Any]] = []
    for op in writes_repo.operations_in_states(ctx.db, (OperationState.UNCERTAIN,)):
        if op.lease_owner is not None:
            continue  # being sent or reconciled right now
        calendar = op.kind.value.startswith("calendar.")
        found.append(
            {
                "handle": op.handle,
                "kind": op.kind.value,
                "state": op.state.value,
                "source": op.source_id,
                "attempted_at": _iso(op.dispatched_at),
                "advice": "Check the calendar for this event."
                if calendar
                else "Check the Sent folder for this message.",
                "rendered": describe_intent(op.intent(), limit=None, refs=op.refs())[0],
                **_resend_facts(ctx, op),
            }
        )
    return {"operations": found}


def _resend_facts(ctx: Context, op: OperationRow) -> dict[str, Any]:
    """What the harness's one 24-hour look found for a send, and any resend (W-37, W-38)."""
    resent = writes_repo.resend_of(ctx.db, op.handle)
    return {
        "recheck": recheck_text(op.recheck_result, op.recheck_json),
        "rechecked_at": _iso(op.rechecked_at),
        "redo_of": op.redo_of,
        "resend": None
        if resent is None
        else {"handle": resent.handle, "state": resent.state.value},
    }


def parse_day(text: str | None, field: str) -> date | None:
    """A `YYYY-MM-DD` day, or None when none was given."""
    if text is None:
        return None
    try:
        return datetime.strptime(text, "%Y-%m-%d").date()  # noqa: DTZ007 (a date only)
    except ValueError:
        raise ChamberlainError(
            ErrorCode.REQUEST_INVALID, "A day is YYYY-MM-DD.", field=field
        ) from None
