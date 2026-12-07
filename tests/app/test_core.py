"""App.call."""

from datetime import UTC, datetime

import pytest

from chamberlain.app.context import Context, Handler, Result
from chamberlain.app.core import App
from chamberlain.app.doctor import make_doctor
from chamberlain.app.wiring import build_app
from chamberlain.limits import MAX_REPLY_CHARS
from chamberlain.ports.clock import ManualClock
from chamberlain.schema.base import Model, ToolName
from chamberlain.schema.envelope import GuidanceItem, NextStep, Reply
from chamberlain.schema.errors import ChamberlainError, ErrorCategory, ErrorCode
from chamberlain.schema.registry import ToolSpec
from chamberlain.schema.tools import (
    GuideRequest,
    GuideResponse,
    GuideRule,
    StartRequest,
    StartResponse,
    ToolRequest,
)
from chamberlain.writes.repo import audit_rows

SESSION = "ses_0123456789abcdef"
OPERATION = "op_0123456789abcdef"


def start(ctx: Context, request: StartRequest) -> Result:
    step = NextStep(tool=ToolName.NEXT, args={"limit": 5}, why="See what is waiting.")
    return Result(StartResponse(session=SESSION, now=ctx.clock.now()), next=(step,))


def app_with(ctx: Context, **handlers: Handler) -> App:
    return App(ctx, {ToolName(name): handler for name, handler in handlers.items()})


def test_t3_a_handler_result_becomes_an_ok_envelope_and_3_related_checks(ctx: Context) -> None:
    # a_handler_result_becomes_an_ok_envelope
    reply = app_with(ctx, start=start).call("start", {"agent": "test"})
    assert reply.ok
    assert isinstance(reply.data, StartResponse)
    assert reply.data.now == datetime(2026, 1, 5, 9, 0, tzinfo=UTC)
    assert reply.next[0].tool is ToolName.NEXT

    # unknown_tool_and_bad_request_are_invalid_requests
    app = app_with(ctx, start=start)
    unknown = app.call("briefing", {})
    assert unknown.error is not None
    assert unknown.error.code is ErrorCode.REQUEST_UNKNOWN_TOOL
    bad = app.call("start", {"purpose": "world domination"})
    assert bad.error is not None
    assert bad.error.category is ErrorCategory.INVALID_REQUEST
    assert bad.error.field == "purpose"
    assert bad.error.example is not None

    # t3_tools_need_a_session_except_start_guide_doctor
    reply = app_with(ctx).call("do", {"operation": OPERATION})
    assert reply.error is not None
    assert reply.error.code is ErrorCode.SESSION_REQUIRED

    # a_tool_without_a_handler_is_unsupported_not_a_crash
    reply = app_with(ctx).call("do", {"operation": OPERATION, "session": SESSION})
    assert reply.error is not None
    assert reply.error.code is ErrorCode.TOOL_NOT_IMPLEMENTED
    assert reply.error.category is ErrorCategory.UNSUPPORTED


def test_e14_e2_e4_the_session_reaches_the_handler_through_the_and_3_related_checks(
    ctx: Context,
) -> None:
    # the_session_reaches_the_handler_through_the_context
    seen: list[str | None] = []

    def guide(inner: Context, request: GuideRequest) -> Result:
        seen.append(inner.session)
        return Result(GuideResponse())

    app_with(ctx, guide=guide).call("guide", {"session": SESSION})
    assert seen == [SESSION]

    # e14_a_chamberlain_error_keeps_its_code_and_anything_else_is_internal
    def refuses(inner: Context, request: ToolRequest) -> Result:
        raise ChamberlainError(ErrorCode.GRANT_REQUIRED, "No grant covers this.")

    def crashes(inner: Context, request: ToolRequest) -> Result:
        raise ZeroDivisionError("secret internal detail")

    refused = app_with(ctx, start=refuses).call("start", {})
    assert refused.error is not None
    assert refused.error.code is ErrorCode.GRANT_REQUIRED
    crashed = app_with(ctx, start=crashes).call("start", {})
    assert crashed.error is not None
    assert crashed.error.code is ErrorCode.INTERNAL_UNEXPECTED
    assert "secret" not in crashed.model_dump_json()

    # e2_an_oversized_reply_is_replaced_not_truncated_or_recorded_as_delivered
    delivered: list[str] = []

    def big_guide(inner: Context, request: GuideRequest) -> Result:
        rules = tuple(
            GuideRule(id=f"rule.number{i}", version=1, title="t", text="x" * 500) for i in range(20)
        )
        return Result(GuideResponse(rules=rules), on_reply=lambda: delivered.append("guide"))

    reply = app_with(ctx, guide=big_guide).call("guide", {})
    assert reply.error is not None
    assert reply.error.code is ErrorCode.REPLY_TOO_LARGE
    assert len(reply.model_dump_json()) < MAX_REPLY_CHARS
    assert delivered == []

    # e4_a_handler_cannot_return_an_invalid_next_step
    def start_badly(inner: Context, request: StartRequest) -> Result:
        step = NextStep(tool=ToolName.DO, args={"operation": "not a handle"}, why="")
        return Result(StartResponse(session=SESSION, now=inner.clock.now()), next=(step,))

    reply = app_with(ctx, start=start_badly).call("start", {})
    assert reply.error is not None
    assert reply.error.code is ErrorCode.REQUEST_INVALID


class _Hooks:
    def __init__(self, fail_tick: bool = False) -> None:
        self.ticks = 0
        self.fail_tick = fail_tick

    def guard(self, ctx: Context, spec: ToolSpec, request: ToolRequest) -> None:
        return None

    def resolve_session(self, ctx: Context, request: ToolRequest) -> str | None:
        return None

    def tick(self, ctx: Context) -> None:
        self.ticks += 1
        if self.fail_tick:
            raise RuntimeError("a detector blew up")

    def decorate(
        self, ctx: Context, spec: ToolSpec, request: ToolRequest, reply: Reply[Model]
    ) -> Reply[Model]:
        item = GuidanceItem(id="start.first", version=1, text="Work through what is due.")
        return reply.model_copy(update={"guidance": (item,)})


def test_t5_a19_a7_g23_every_call_ticks_first_and_is_decorated_after_and_3_related_checks(
    ctx: Context,
) -> None:
    # t5_a19_every_call_ticks_first_and_is_decorated_after
    hooks = _Hooks()
    reply = App(ctx, {ToolName.START: start}, hooks).call("start", {})
    assert hooks.ticks == 1
    assert [item.id for item in reply.guidance] == ["start.first"]

    # a7_a_failing_tick_does_not_fail_the_tool
    hooks = _Hooks(fail_tick=True)
    reply = App(ctx, {ToolName.START: start}, hooks).call("start", {})
    assert reply.ok
    assert hooks.ticks == 1

    # every call writes one tool_calls row: codes, size, guidance ids and no content
    app = app_with(ctx, start=start)
    audited = len(audit_rows(ctx.db))
    app.call("start", {"agent": "private-agent-label"})
    app.call("do", {"operation": OPERATION, "session": SESSION})
    rows = ctx.db.execute("SELECT * FROM tool_calls ORDER BY id DESC LIMIT 2").fetchall()[::-1]
    assert [(row["tool"], row["error_code"]) for row in rows] == [
        ("start", None),
        ("do", "tool.not_implemented"),
    ]
    assert rows[1]["session"] == SESSION
    assert len(audit_rows(ctx.db)) == audited
    assert "private-agent-label" not in repr([tuple(row) for row in rows])

    # doctor_reports_the_schema_checks
    reply = App(ctx, {ToolName.DOCTOR: make_doctor()}).call("doctor", {"check": "schema"})
    assert reply.ok
    dumped = reply.model_dump(mode="json")["data"]["checks"]
    assert {check["id"]: check["status"] for check in dumped} == {
        "schema.migrations": "ok",
        "schema.table_classes": "ok",
    }


def test_r10_the_wired_app_runs_doctor_and_preserves_the_tool_guard(
    clock: ManualClock, tmp_path_factory: pytest.TempPathFactory, ctx: Context
) -> None:
    # build_app_opens_a_store_under_the_data_root
    root = tmp_path_factory.mktemp("root") / "data"
    app = build_app(root, clock=ManualClock())
    try:
        assert app.call("doctor", {}).ok
    finally:
        app.close()
    assert (root / "chamberlain.sqlite3").exists()

    # r10_a_guard_that_raises_stops_the_tool_before_tick_and_handler
    class Stopper(_Hooks):
        def guard(self, ctx: Context, spec: ToolSpec, request: ToolRequest) -> None:
            raise ChamberlainError(ErrorCode.SESSION_STALE, "Stop.")

    hooks = Stopper()
    called: list[str] = []

    def handler(c: Context, request: StartRequest) -> Result:
        called.append("ran")
        return start(c, request)

    reply = App(ctx, {ToolName.START: handler}, hooks).call("start", {})
    assert reply.error is not None
    assert reply.error.code is ErrorCode.SESSION_STALE
    assert hooks.ticks == 0
    assert called == []
    assert [item.id for item in reply.guidance] == ["start.first"]
