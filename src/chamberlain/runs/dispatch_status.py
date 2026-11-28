"""Keep the operator tick's current delivery failure visible in the viewer."""

from datetime import datetime

from pydantic import ValidationError

from chamberlain.app.context import Context
from chamberlain.runs.tuning import MAX_LATE
from chamberlain.schema.base import Model
from chamberlain.schema.errors import ChamberlainError, ErrorCode
from chamberlain.store.schema import DISPATCH_PROBLEM_KEY, get_state, set_state

VISIBLE = frozenset(
    {
        ErrorCode.SOURCE_UNAVAILABLE,
        ErrorCode.SOURCE_NOT_CONFIGURED,
        ErrorCode.SOURCE_SIGN_IN_NEEDED,
        ErrorCode.OPERATION_UNCERTAIN,
    }
)


class DispatchProblem(Model):
    code: ErrorCode
    message: str
    at: datetime


def read(ctx: Context) -> DispatchProblem | None:
    if not ctx.dispatch_passes or ctx.rehearsal:
        return None
    saved = get_state(ctx.db, DISPATCH_PROBLEM_KEY)
    if not saved:
        return None
    try:
        problem = DispatchProblem.model_validate_json(saved)
        if problem.at.utcoffset() is not None and ctx.clock.now() - MAX_LATE <= problem.at:
            return problem
    except ValidationError:
        pass
    return None


def record(ctx: Context, error: ChamberlainError | None) -> None:
    if error is None or error.code not in VISIBLE:
        if get_state(ctx.db, DISPATCH_PROBLEM_KEY):
            set_state(ctx.db, ctx.clock, DISPATCH_PROBLEM_KEY, "")
        return
    current = read(ctx)
    if current is None or (current.code, current.message) != (error.code, error.message):
        state = DispatchProblem(code=error.code, message=error.message, at=ctx.clock.now())
        set_state(ctx.db, ctx.clock, DISPATCH_PROBLEM_KEY, state.model_dump_json())
