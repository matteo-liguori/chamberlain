"""Agent-facing card workflows through the wired app and synthetic store."""

from typing import Any

import pytest

from chamberlain.app.context import Context
from chamberlain.app.core import App
from chamberlain.app.wiring import app_handlers
from chamberlain.attention.handlers import HOOKS
from chamberlain.domain.timefmt import parse, plus
from chamberlain.limits import ARTIFACT_DEFAULT_DAYS, ARTIFACT_MAX_DAYS
from chamberlain.ports.clock import ManualClock
from chamberlain.schema.base import Model
from chamberlain.schema.errors import ErrorCode
from chamberlain.schema.tools import (
    ArtifactView,
    CardAck,
    CardResponse,
    CardView,
    FindResponse,
    KeepResponse,
    NextResponse,
    OpenResponse,
    StartResponse,
)


@pytest.fixture
def app(ctx: Context) -> App:
    return App(ctx, app_handlers(), HOOKS)


def call[T: Model](app: App, response: type[T], tool: str, **args: Any) -> T:
    reply = app.call(tool, args)
    assert isinstance(reply.data, response), reply.error
    return reply.data


def full(app: App, session: str, handle: str) -> CardView:
    """The whole card, as `open` shows it; card writes reply with a compact ack."""
    view = call(app, OpenResponse, "open", session=session, handle=handle, part="summary").view
    assert isinstance(view, CardView)
    return view


def start(app: App) -> StartResponse:
    return call(app, StartResponse, "start", agent="card review test", purpose="scheduled")


def test_card_review_returns_on_new_date_after_acknowledgement_and_ordinary_edit(
    app: App, clock: ManualClock
) -> None:
    first = start(app)
    created = call(
        app,
        CardResponse,
        "card",
        session=first.session,
        op="create",
        fields={"title": "Supplier renewal", "review_at": plus(clock.now(), days=7)},
    ).card

    clock.advance(hours=7 * 24)
    due = start(app)
    [item] = [w for w in due.work if w.kind == "card.review_due"]
    assert item.subject == created.handle
    call(app, NextResponse, "next", session=due.session, handled=[item.event])
    later = plus(clock.now(), days=7)
    call(
        app,
        CardResponse,
        "card",
        session=due.session,
        op="update",
        card=created.handle,
        fields={"position": "Keep open while waiting for renewal terms.", "review_at": later},
    )
    edited = call(
        app,
        CardResponse,
        "card",
        session=due.session,
        op="update",
        card=created.handle,
        fields={"goal": "Confirm supplier pricing"},
    ).card
    assert full(app, due.session, created.handle).review_at == parse(later)

    # No intervening poll saw the future date. The new date itself distinguishes the event.
    clock.advance(hours=7 * 24)
    next_pass = start(app)
    [review] = [w for w in next_pass.work if w.kind == "card.review_due"]
    assert review.subject == edited.handle
    assert review.event != item.event
    call(
        app,
        CardResponse,
        "card",
        session=next_pass.session,
        op="update",
        card=created.handle,
        fields={"review_at": None},
    )
    assert full(app, next_pass.session, created.handle).review_at == parse(
        plus(clock.now(), days=7)
    )


def test_card_without_review_date_gets_one_week_and_returns_until_rescheduled(
    app: App, clock: ManualClock
) -> None:
    first = start(app)
    created = call(
        app, CardResponse, "card", session=first.session, op="create", fields={"title": "Lease"}
    ).card
    assert full(app, first.session, created.handle).review_at == parse(plus(clock.now(), days=7))

    clock.advance(hours=7 * 24)
    due = start(app)
    [item] = [w for w in due.work if w.kind == "card.review_due"]
    call(app, NextResponse, "next", session=due.session, handled=[item.event])
    clock.advance(hours=24)
    again = start(app)
    assert [w.subject for w in again.work if w.kind == "card.review_due"] == [created.handle]


def test_overdue_action_opens_current_parent_card(app: App, clock: ManualClock) -> None:
    first = start(app)
    fields = {
        "title": "Hotel booking",
        "goal": "Get an accessible room",
        "position": "Reception has the request and owes us confirmation.",
    }
    card = call(app, CardResponse, "card", session=first.session, op="create", fields=fields).card
    added = call(
        app,
        CardResponse,
        "card",
        session=first.session,
        op="add_action",
        card=card.handle,
        action_fields={"title": "Call reception", "due_at": plus(clock.now(), days=-7)},
    )
    assert added.action is not None
    action = full(app, first.session, card.handle).actions[0]
    assert added.action.handle == action.handle
    due = start(app)
    [seen] = [w for w in due.work if w.kind == "action.due"]
    call(app, NextResponse, "next", session=due.session, handled=[seen.event])
    clock.advance(hours=24)
    next_pass = start(app)
    [item] = [w for w in next_pass.work if w.kind == "action.due"]
    assert item.event != seen.event
    assert item.subject == action.handle
    opened = call(
        app, OpenResponse, item.next.tool.value, session=next_pass.session, **item.next.args
    )
    view = opened.view
    assert isinstance(view, CardView)
    assert view.handle == card.handle
    assert (view.title, view.goal, view.position) == (
        fields["title"],
        fields["goal"],
        fields["position"],
    )
    assert view.actions == (action,)


def test_review_renews_only_unexpired_action_artifacts_and_finish_releases_them(
    app: App, clock: ManualClock
) -> None:
    session = start(app).session
    card = call(app, CardResponse, "card", session=session, op="create", fields={"title": "Quotes"})
    added = call(
        app,
        CardResponse,
        "card",
        session=session,
        op="add_action",
        card=card.card.handle,
        action_fields={"title": "Check the estimates"},
    )
    assert added.action is not None
    action = added.action

    def keep(text: str, hours: int) -> KeepResponse:
        return call(
            app,
            KeepResponse,
            "keep",
            session=session,
            kind="artifact",
            owner=action.handle,
            reason="Review the estimates",
            text=text,
            expires_in_hours=hours,
        )

    def stored(item: KeepResponse) -> ArtifactView:
        opened = call(app, OpenResponse, "open", session=session, handle=item.handle)
        assert isinstance(opened.view, ArtifactView)
        return opened.view

    ordinary = keep("Estimate one", ARTIFACT_DEFAULT_DAYS * 24)
    long_lived = keep("Estimate two", (ARTIFACT_MAX_DAYS + 1) * 24)
    assert long_lived.expires_at == parse(plus(clock.now(), days=ARTIFACT_MAX_DAYS))
    short_lived = keep("Old estimate", 1)

    clock.advance(hours=(ARTIFACT_DEFAULT_DAYS - 1) * 24)
    session = start(app).session
    opened = call(app, OpenResponse, "open", session=session, handle=action.handle)
    assert opened.view.handle == action.handle
    assert stored(ordinary).expires_at == ordinary.expires_at
    call(app, CardResponse, "card", session=session, op="review_action", action=action.handle)
    assert stored(ordinary).expires_at == parse(plus(clock.now(), days=ARTIFACT_DEFAULT_DAYS))
    assert stored(long_lived).expires_at == long_lived.expires_at
    expired = app.call("open", {"session": session, "handle": short_lived.handle, "part": "body"})
    assert expired.error is not None
    assert expired.error.code in {ErrorCode.ARTIFACT_EXPIRED, ErrorCode.REQUEST_UNKNOWN_HANDLE}

    clock.advance(hours=48)
    session = start(app).session
    readable = call(app, OpenResponse, "open", session=session, handle=ordinary.handle, part="body")
    assert readable.content is not None
    assert readable.content.text == "Estimate one"
    call(
        app,
        CardResponse,
        "card",
        session=session,
        op="finish_action",
        action=action.handle,
        outcome="Estimates compared.",
    )
    assert stored(ordinary).state == "released"


def test_card_search_defaults_to_open_and_allows_explicit_closed_lookup(app: App) -> None:
    session = start(app).session

    def create(title: str) -> CardAck:
        return call(
            app, CardResponse, "card", session=session, op="create", fields={"title": title}
        ).card

    current = create("Supplier negotiation")
    old = create("Earlier supplier negotiation")
    call(
        app,
        CardResponse,
        "card",
        session=session,
        op="close",
        card=old.handle,
        outcome="Declined the earlier quote.",
    )
    search = {"session": session, "scope": "cards", "query": "supplier negotiation"}
    assert [hit.handle for hit in call(app, FindResponse, "find", **search).hits] == [
        current.handle
    ]
    assert [
        hit.handle for hit in call(app, FindResponse, "find", **search, state="closed").hits
    ] == [old.handle]


def test_start_says_why_once_for_a_run_of_due_actions_and_keeps_each_call(
    app: App, clock: ManualClock
) -> None:
    first = start(app)
    card = call(
        app, CardResponse, "card", session=first.session, op="create", fields={"title": "Chores"}
    ).card
    for title in ("Ring", "Write", "Visit"):
        call(
            app,
            CardResponse,
            "card",
            session=first.session,
            op="add_action",
            card=card.handle,
            action_fields={"title": title, "due_at": plus(clock.now(), days=-1)},
        )
    due = [w for w in start(app).work if w.kind == "action.due"]
    assert len(due) == 3
    assert due[0].next.why is not None
    assert [w.next.why for w in due[1:]] == [None, None]
    assert all(w.next.tool.value == "open" and w.next.args["handle"] == card.handle for w in due)
