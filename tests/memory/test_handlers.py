"""The five tools through App.call, with golden replies.

Random handles are numbered in order of appearance before
a reply is compared with its golden file; set CHAMBERLAIN_UPDATE_GOLDEN=1 to
rewrite the files after an intended change.
"""

import json
import os
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from memory_helpers import SESSION, add_grant, add_operation, blobs, normalise

from chamberlain.app.context import Context, Services
from chamberlain.app.core import App
from chamberlain.app.doctor import make_doctor
from chamberlain.domain.canonical import sha256_bytes
from chamberlain.domain.handles import HandleKind
from chamberlain.domain.mail import MailQuery
from chamberlain.limits import MAX_REPLY_CHARS, PAGE_CHARS
from chamberlain.memory.artifacts import Budgets
from chamberlain.memory.handlers import DOCTOR_CHECKS, HANDLERS
from chamberlain.ports.clock import ManualClock
from chamberlain.schema.base import Model, ToolName
from chamberlain.schema.envelope import Reply
from chamberlain.schema.errors import ErrorCode
from chamberlain.schema.tools import (
    CardLink,
    CardResponse,
    FindResponse,
    KeepResponse,
    OpenResponse,
    Range,
)
from chamberlain.writes import repo as writes_repo
from chamberlain_dev.fakes import FakeProvider

GOLDEN = Path(__file__).parent / "golden"

pytestmark = pytest.mark.usefixtures("session")


def call(app: App, tool: str, **request: Any) -> Reply[Model]:
    reply = app.call(tool, {"session": SESSION, **request})
    assert len(reply.model_dump_json(exclude_none=True)) <= MAX_REPLY_CHARS  # E-2
    return reply


def golden(name: str, reply: Reply[Model]) -> None:
    text = normalise(json.dumps(reply.model_dump(mode="json", exclude_none=True), indent=2))
    path = GOLDEN / f"{name}.json"
    if os.environ.get("CHAMBERLAIN_UPDATE_GOLDEN") == "1":
        path.parent.mkdir(exist_ok=True)
        path.write_text(text + "\n", encoding="utf-8", newline="\n")
    assert path.read_text(encoding="utf-8") == text + "\n", f"{name} differs from its golden file"


def card_of(reply: Reply[Model]) -> Any:
    assert isinstance(reply.data, CardResponse), reply.error
    return reply.data.card


def action_of(reply: Reply[Model]) -> Any:
    assert isinstance(reply.data, CardResponse), reply.error
    assert reply.data.action is not None
    return reply.data.action


def recognise_of(app: App, handle: str) -> str:
    opened = call(app, "open", handle=handle)
    assert opened.data is not None
    return str(opened.data.model_dump(mode="json")["view"]["recognise"])


def test_the_card_hint_round_trips_and_is_cleared_at_close(app: App) -> None:
    card = card_of(
        call(app, "card", op="create", fields={"title": "Evidence only", "recognise": "AB-1234"})
    )
    assert recognise_of(app, card.handle) == "AB-1234"
    card = card_of(call(app, "card", op="update", card=card.handle, fields={"goal": "File it"}))
    assert card.changed == ("goal",)
    assert recognise_of(app, card.handle) == "AB-1234"
    card = card_of(
        call(app, "card", op="update", card=card.handle, fields={"recognise": "case@example.org"})
    )
    assert recognise_of(app, card.handle) == "case@example.org"
    closed = card_of(call(app, "card", op="close", card=card.handle, outcome="Filed."))
    assert recognise_of(app, closed.handle) == ""


def test_a_card_write_replies_with_the_handle_version_and_changes_not_the_card(app: App) -> None:
    body = "Reception owes us a confirmation of the accessible room. " * 8
    created = call(
        app, "card", op="create", fields={"title": "Hotel", "goal": "A room", "position": body}
    )
    assert isinstance(created.data, CardResponse)
    assert created.data.model_dump(mode="json", exclude_none=True)["card"].keys() == {
        "handle",
        "version",
    }
    card = created.data.card
    updated = call(app, "card", op="update", card=card.handle, fields={"position": body + "x"})
    assert isinstance(updated.data, CardResponse)
    dumped = updated.data.model_dump(mode="json", exclude_none=True)
    assert dumped == {
        "card": {"handle": card.handle, "version": card.version + 1, "changed": ["position"]}
    }
    added = call(app, "card", op="add_action", card=card.handle, action_fields={"title": "Ring"})
    assert isinstance(added.data, CardResponse)
    assert added.data.card.changed == ("actions",)
    assert added.data.action is not None
    assert added.data.action.state == "open"
    opened = call(app, "open", handle=card.handle)
    assert opened.data is not None
    view = opened.data.model_dump(mode="json")["view"]
    assert [a["handle"] for a in view["actions"]] == [added.data.action.handle]


def test_t12a_card_link_stores_a_real_ref_and_can_be_retried(app: App, ctx: Context) -> None:
    card = card_of(call(app, "card", op="create", fields={"title": "Existing matter"}))
    ref = ctx.services.refs.remember(
        HandleKind.MESSAGE, "mail:test", "synthetic-locator", "<new@example.org>"
    )
    event = ctx.services.refs.remember(HandleKind.CALENDAR_EVENT, "calendar:test", "event-42")
    linked = card_of(call(app, "card", op="link", card=card.handle, ref=ref))
    again = card_of(call(app, "card", op="link", card=card.handle, ref=ref))
    assert linked.version == card.version + 1
    assert again.version == linked.version
    assert call(app, "card", op="link", card=card.handle, ref=event).ok
    stored = ctx.db.execute(
        "SELECT ref, internet_message_id, event_id FROM card_links WHERE card = ?", (card.handle,)
    ).fetchall()
    assert {tuple(row) for row in stored} == {
        (ref, "<new@example.org>", None),
        (event, None, "event-42"),
    }

    first = call(app, "open", handle=card.handle, length=1)
    second = call(app, "open", handle=card.handle, offset=1)
    assert isinstance(first.data, OpenResponse)
    assert isinstance(second.data, OpenResponse)
    assert first.data.range == Range(offset=0, length=1, total=2)
    assert second.data.range == Range(offset=1, length=1, total=2)
    assert first.data.linked_items == (CardLink(handle=event, kind="calendar_event"),)
    assert second.data.linked_items == (CardLink(handle=ref, kind="message"),)

    unlinked = card_of(call(app, "card", op="unlink", card=card.handle, ref=event))
    again = card_of(call(app, "card", op="unlink", card=card.handle, ref=event))
    assert unlinked.version == linked.version + 2
    assert again.version == unlinked.version
    opened = call(app, "open", handle=card.handle)
    assert isinstance(opened.data, OpenResponse)
    assert opened.data.linked_items == (CardLink(handle=ref, kind="message"),)
    assert ctx.services.refs.locate(event) == ("calendar:test", "event-42")


def test_t10_keep_without_a_live_owner_is_refused_with_a_fix_golden(app: App, ctx: Context) -> None:
    unknown = call(
        app, "keep", kind="artifact", owner="act_0123456789abcdef", reason="r", text="orphan bytes"
    )
    golden("keep_no_owner", unknown)
    assert blobs(ctx.data_root) == set()
    card = card_of(call(app, "card", op="create", fields={"title": "Evidence only"})).handle
    open_action = action_of(
        call(app, "card", op="add_action", card=card, action_fields={"title": "Ring"})
    ).handle
    for kind in ("artifact", "note"):  # two checks, one for each
        refused = call(app, "keep", kind=kind, owner=card, reason="r", text="body")
        assert refused.error is not None
        assert refused.error.code.value == "artifact.no_owner"
        assert open_action in refused.error.fix
        assert "add_action" in refused.error.fix

    ended_action = action_of(
        call(app, "card", op="add_action", card=card, action_fields={"title": "short"})
    ).handle
    call(app, "card", op="finish_action", action=ended_action, outcome="Done.")
    ended = call(app, "keep", kind="note", owner=ended_action, reason="r", text="late")
    assert ended.error is not None
    assert ended.error.code.value == "artifact.owner_ended"


def test_m27_keep_enforces_the_apps_configured_budget(ctx: Context, action: str) -> None:
    services = Services.bind(
        ctx.db, ctx.clock, ctx.data_root, policy=ctx.write_policy, budgets=Budgets(total_bytes=4)
    )
    app = App(replace(ctx, services=services), HANDLERS)
    reply = call(app, "keep", kind="artifact", owner=action, reason="draft", text="five!")
    assert reply.error is not None
    assert reply.error.code is ErrorCode.STORAGE_OVER_BUDGET
    assert blobs(ctx.data_root) == set()


def test_t11_m20_forget_routes_grants_and_operations_to_writes_and_1_related_checks(
    app: App, ctx: Context, clock: ManualClock, fake: FakeProvider
) -> None:
    # t11_forget_routes_grants_and_operations_to_writes
    add_grant(ctx.db, clock, "grant_route00000001")
    add_operation(ctx.db, clock, "op_route000000001", "proposed")
    grant = call(app, "forget", handle="grant_route00000001")
    operation = call(app, "forget", handle="op_route000000001")
    assert grant.ok
    assert operation.ok
    grant_row = writes_repo.get_grant(ctx.db, "grant_route00000001")
    op_row = writes_repo.get_operation(ctx.db, "op_route000000001")
    assert grant_row is not None
    assert op_row is not None
    assert grant_row.state.value == "revoked"
    assert op_row.state.value == "cancelled"
    assert call(app, "forget", handle="card_0123456789abcdef").error is not None

    # m20_keep_caches_a_body_and_an_attachment_only_with_an_owner
    fake.mail.add_message(
        "mail:test",
        internet_message_id="<cache@x>",
        body="Cache this body",
        attachments=(("quote.pdf", b"%PDF-bytes"),),
    )
    found = call(app, "find", scope="mail")
    assert isinstance(found.data, FindResponse)
    message = found.data.hits[0].handle
    card = card_of(call(app, "card", op="create", fields={"title": "Caches"})).handle
    action = action_of(
        call(app, "card", op="add_action", card=card, action_fields={"title": "Read it"})
    ).handle
    body = call(app, "keep", kind="artifact", owner=action, reason="body", from_handle=message)
    attachment = call(
        app,
        "keep",
        kind="artifact",
        owner=action,
        reason="the quote",
        from_handle=message,
        attachment="a1",
    )
    assert isinstance(body.data, KeepResponse)
    assert isinstance(attachment.data, KeepResponse)
    assert body.data.sha256 == sha256_bytes(b"Cache this body")
    assert attachment.data.sha256 == sha256_bytes(b"%PDF-bytes")
    assert call(app, "open", handle=attachment.data.handle).ok
    assert fake.mail.is_unread("mail:test", next(iter(_locators(fake))))
    without = call(
        app, "keep", kind="artifact", owner="op_nope0000000000", reason="r", from_handle=message
    )
    assert without.error is not None


def _locators(fake: FakeProvider) -> list[str]:
    return [m.locator for m in fake.mail.search("mail:test", MailQuery()).items]


def test_m17_t3_find_pages_stay_under_the_budget_and_replies_and_1_related_checks(
    app: App, fake: FakeProvider
) -> None:
    # m17_find_pages_stay_under_the_budget_and_replies_under_the_cap
    for index in range(60):
        fake.mail.add_message(
            "mail:test",
            internet_message_id=f"<p{index}@x>",
            subject="s" * 190,
            body="b" * 5000,
        )
    cursor: str | None = None
    seen = 0
    for _ in range(20):
        request: dict[str, Any] = {"scope": "mail", "limit": 25}
        if cursor:
            request["cursor"] = cursor
        reply = call(app, "find", **request)
        assert isinstance(reply.data, FindResponse)
        assert sum(len(h.model_dump_json(exclude_none=True)) for h in reply.data.hits) <= PAGE_CHARS
        seen += len(reply.data.hits)
        assert reply.coverage is not None
        if reply.coverage.complete:
            break
        cursor = reply.coverage.cursor
    assert seen == 60

    # t3_a_session_is_required
    reply = app.call("find", {"scope": "cards"})
    assert reply.error is not None
    assert reply.error.code.value == "session.required"


def test_m23_doctor_storage_checks_report_through_the_app(ctx: Context) -> None:
    handlers = {**HANDLERS, ToolName.DOCTOR: make_doctor(DOCTOR_CHECKS)}
    reply = App(ctx, handlers).call("doctor", {"check": "storage"})
    assert reply.ok
    data = reply.data
    assert data is not None
    ids = {c["id"] for c in data.model_dump()["checks"]}
    assert {"storage.sweep", "storage.deletions", "storage.orphans", "storage.budget"} <= ids


@pytest.mark.parametrize(
    ("kind", "owner_kind"), [("note", "action"), ("evidence", "card"), ("artifact", "action")]
)
def test_keep_kinds_preserve_contents_through_the_tool(
    app: App, kind: str, owner_kind: str
) -> None:
    card = card_of(call(app, "card", op="create", fields={"title": "Owner"})).handle
    action = action_of(
        call(app, "card", op="add_action", card=card, action_fields={"title": "Next"})
    ).handle
    kept = call(
        app,
        "keep",
        kind=kind,
        owner=card if owner_kind == "card" else action,
        reason="test",
        text="retained text",
    )
    assert isinstance(kept.data, KeepResponse)
    assert kept.data.kind == kind
    assert kept.data.sha256 == sha256_bytes(b"retained text")
    if kind == "artifact":
        opened = call(app, "open", handle=kept.data.handle, part="body")
        assert opened.data is not None
        assert opened.data.model_dump(mode="json")["content"]["text"] == "retained text"
        assert call(app, "forget", handle=kept.data.handle).ok
