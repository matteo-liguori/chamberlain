"""The viewer's pending owner actions and exact held drafts, with the reports to submit."""

from dataclasses import asdict
from typing import Any

from chamberlain.app.context import Context
from chamberlain.domain.grants import GrantState
from chamberlain.domain.intents import MailSend
from chamberlain.limits import MAIL_BODY_MAX, OUTCOME_MAX
from chamberlain.memory import repo as memory_repo
from chamberlain.memory.cards import CardService
from chamberlain.runs import appointments
from chamberlain.runs.report_repo import waiting_for_owner
from chamberlain.safety import approvals as confirm
from chamberlain.safety.policy import recipients_of
from chamberlain.schema.errors import ChamberlainError, ErrorCode
from chamberlain.store.db import transaction
from chamberlain.store.migrate import stamp
from chamberlain.surface.viewer import requests_api
from chamberlain.surface.viewer.routes import Request
from chamberlain.writes import held, repo
from chamberlain.writes.control import release_holds
from chamberlain.writes.core import Engine
from chamberlain.writes.models import GrantRow, OperationRow
from chamberlain.writes.render import describe_intent
from chamberlain.writes.send_rules import send_rules

MAX_DRAFT_REQUEST = MAIL_BODY_MAX * 6 + 1024  # JSON escape per character, plus envelope


OWNER_OUTCOMES = {
    "seen": "Seen by the owner.",
    "done": "Done by the owner.",
    "decline": "The owner is not doing it.",
}
"""The outcome line recorded for each button; any other outcome is the owner's typed answer."""


def _action(ctx: Context, handle: str) -> tuple[memory_repo.Row, memory_repo.Row] | None:
    action = memory_repo.get_action(ctx.db, handle)
    if (
        action is None
        or action["state"] != "open"
        or not action["for_owner"]
        or action["important"]
        or action["permission_grant"] is not None
    ):
        return None
    card = memory_repo.get_card(ctx.db, str(action["card"]))
    if card is None or card["state"] != "open":
        return None
    return action, card


def _active_drafts(ctx: Context) -> list[tuple[GrantRow, OperationRow]]:
    rows = repo.grants_in_states(ctx.db, (GrantState.PROPOSED,))
    return [(grant, op) for grant in rows if (op := held.pending_draft(ctx, grant)) is not None]


def draft_for(ctx: Context, handle: str) -> tuple[str, str] | None:
    """The (operation, stored body) of the held draft that a grant or its action names."""
    for grant, op in _active_drafts(ctx):
        if handle in (grant.handle, grant.action):
            intent = op.intent()
            assert isinstance(intent, MailSend)
            return op.handle, intent.body
    return None


def _action_card(ctx: Context, action: memory_repo.Row, card: memory_repo.Row) -> dict[str, Any]:
    return {
        "handle": action["handle"],
        "kind": "action",
        "title": action["title"],
        "card": card["handle"],
        "card_title": card["title"],
        "version": card["version"],
        "since": action["created_at"],
        "ask": action["ask"],
        "position": card["position"],
        "notes": [row["text"] for row in memory_repo.notes_of(ctx.db, action["handle"])],
    }


def _draft_card(ctx: Context, grant: GrantRow, op: OperationRow) -> dict[str, Any]:
    intent = op.intent()
    assert isinstance(intent, MailSend)
    parent = _action(ctx, grant.action) if grant.action else None
    related = _action_card(ctx, *parent) if parent else {}
    headers, _ = describe_intent(intent.model_copy(update={"body": ""}), limit=None, refs=op.refs())
    known = repo.known_recipients(ctx.db, op.source_id)
    against = send_rules(ctx, intent, op.card, ready=False)
    return related | {
        "handle": grant.handle,
        "kind": "draft",
        "title": related.get("title", intent.subject),
        "action": grant.action,
        "since": grant.proposed_at.isoformat(),
        "content_sha256": grant.content_sha256,
        "headers": headers,
        "body": intent.body,
        "body_format": intent.body_format,
        "card_rules": against.card_rules,
        "permission": against.permission,
        # Addresses the owner has never written to: the approve button warns of them (Q3).
        "new_recipients": sorted({a.lower() for a in recipients_of(intent)} - known),
    }


def _appointment_card(item: appointments.ImportantDate) -> dict[str, Any]:
    """A due important appointment: a reminder whose OK, seen acknowledges the date."""
    return {
        "handle": item.action,
        "kind": "action",
        "ask": "reminder",
        "title": item.title,
        "card": item.card,
        "card_title": item.card_title,
        "since": item.start,
        "start": item.start,
    }


def listing(request: Request) -> dict[str, Any]:
    """`GET /api/owner`: due important appointments, held drafts and open owner actions, then the
    reports about Chamberlain to submit."""
    ctx = request.ctx
    drafts = _active_drafts(ctx)
    linked = {grant.action for grant, _ in drafts}
    cards = [_draft_card(ctx, grant, op) for grant, op in drafts]
    for ask in waiting_for_owner(ctx.db, stamp(ctx.clock)):
        if ask.action not in linked and (pair := _action(ctx, ask.action)) is not None:
            cards.append(_action_card(ctx, *pair))
    cards.sort(key=lambda item: (item["since"], item["handle"]))
    dates = [_appointment_card(d) for d in appointments.dates(ctx) if d.due]
    return {"cards": dates + cards + requests_api.cards(ctx), "outcome_max": OUTCOME_MAX}


def link_title(ctx: Context, handle: str) -> str | None:
    """Verify that a structured chat reference names a currently pending owner card."""
    if handle.startswith("act_"):
        pair = _action(ctx, handle)
        return None if pair is None else str(pair[0]["title"])
    grant = repo.get_grant(ctx.db, handle)
    if grant is None or (op := held.pending_draft(ctx, grant)) is None:
        return None
    intent = op.intent()
    assert isinstance(intent, MailSend)
    parent = _action(ctx, grant.action) if grant.action else None
    return str(parent[0]["title"]) if parent else intent.subject


def recorded_answer(ctx: Context, handle: str) -> tuple[str, str, str] | None:
    """The (action title, card title, outcome) stored when the owner finished an action."""
    action = memory_repo.get_action(ctx.db, handle)
    if action is None or action["state"] != "done" or action["outcome"] is None:
        return None
    card = memory_repo.get_card(ctx.db, str(action["card"]))
    if card is None:
        return None
    return str(action["title"]), str(card["title"]), str(action["outcome"])


def show(request: Request) -> dict[str, Any]:
    """`GET /api/owner/<handle>`: one open owner card, or the held draft of an action."""
    ctx, handle = request.ctx, request.match["handle"]
    if handle.startswith("act_"):
        pair = _action(ctx, handle)
        if pair is not None:
            for grant, op in _active_drafts(ctx):
                if grant.action == handle:
                    return {"card": _draft_card(ctx, grant, op), "outcome_max": OUTCOME_MAX}
            return {"card": _action_card(ctx, *pair), "outcome_max": OUTCOME_MAX}
    else:
        grant = repo.get_grant(ctx.db, handle)
        if grant is not None and (op := held.pending_draft(ctx, grant)) is not None:
            return {"card": _draft_card(ctx, grant, op), "outcome_max": OUTCOME_MAX}
    raise ChamberlainError(ErrorCode.REQUEST_UNKNOWN_HANDLE, "This owner card is no longer open.")


def _pending(ctx: Context, handle: str) -> tuple[GrantRow, OperationRow]:
    grant = repo.get_grant(ctx.db, handle)
    if grant is None or not grant.is_held:
        raise ChamberlainError(ErrorCode.REQUEST_UNKNOWN_HANDLE, "There is no such held draft.")
    op = held.pending_draft(ctx, grant)
    if op is None:
        raise ChamberlainError(
            ErrorCode.GRANT_NOT_ACTIVE, "This draft is no longer awaiting approval."
        )
    return grant, op


def _edited_body(data: dict[str, Any]) -> str | None:
    if "body" not in data:
        return None
    body = data["body"]
    if isinstance(body, str) and len(body) <= MAIL_BODY_MAX:
        try:
            body.encode("utf-8")
        except UnicodeEncodeError:
            pass
        else:
            return body
    raise ChamberlainError(
        ErrorCode.REQUEST_INVALID, "Give a valid draft body within the length limit."
    )


def send(request: Request) -> dict[str, Any]:
    """`POST /api/owner/<grant>/send`: approve a held draft, perhaps with an edited body."""
    return _send(request, request.match["handle"], request.json)


def send_all(request: Request) -> dict[str, Any]:
    """`POST /api/owner/send-all`: the single send for each listed draft, one after another.

    Each item is what the card's own button sends: the grant, the digest the owner saw and any
    edited body. A draft that cannot go reports why and does not stop the rest."""
    results: list[dict[str, Any]] = []
    for item in request.json.get("drafts", []):
        try:
            results.append({"handle": item["handle"], **_send(request, item["handle"], item)})
        except ChamberlainError as error:
            results.append({"handle": item.get("handle"), "error": error.message})
    return {"results": results}


def _send(request: Request, handle: str, data: dict[str, Any]) -> dict[str, Any]:
    ctx, policy = request.ctx, request.policy
    grant, op = _pending(ctx, handle)
    confirm.check_content(ctx, grant, data.get("content_sha256"))
    body = _edited_body(data)
    original = op.intent()
    assert isinstance(original, MailSend)
    engine = Engine(ctx, policy, actor=confirm.ACTOR)
    edit = None
    if body is not None and body != original.body:
        edit = held.prepare_edit(engine, op, original.model_copy(update={"body": body}))

    with transaction(ctx.db):
        # An approval or discard from another request may have won while prepare ran.
        shown = grant
        grant, op = _pending(ctx, handle)
        if grant.content_sha256 != shown.content_sha256:
            raise ChamberlainError(ErrorCode.OPERATION_ALREADY_SETTLED, "The draft just changed.")
        if edit is not None:
            grant = held.edit_draft(engine, grant, op, edit)
        approved = confirm.confirm_grant(
            ctx, grant.handle, {"content_sha256": grant.content_sha256}
        )
    sent = held.send_approved(ctx, approved, policy)
    if sent is None:
        raise ChamberlainError(
            ErrorCode.OPERATION_ALREADY_SETTLED, "The approved send already changed."
        )
    return {"grant": approved.handle, "send": asdict(sent)}


def discard(request: Request) -> dict[str, Any]:
    """`POST /api/owner/<grant>/discard`: decline a held draft."""
    ctx, handle, data = request.ctx, request.match["handle"], request.json
    grant, _ = _pending(ctx, handle)
    confirm.check_content(ctx, grant, data.get("content_sha256"))
    with transaction(ctx.db):
        grant, op = _pending(ctx, handle)
        confirm.decline_grant(ctx, handle)
        release_holds(ctx.services.artifacts, op)
        if grant.action and not _has_held_draft(ctx, grant.action):
            CardService(ctx.db, ctx.clock).finish_action(
                grant.action, None, "Draft discarded by the owner."
            )
    return {"message": "Draft discarded."}


def respond(request: Request) -> dict[str, Any]:
    """`POST /api/owner/<action>/answer|seen|done|decline`: the owner finishes an open action."""
    match = request.match
    return record_response(request.ctx, match["handle"], match["response"], request.json)


def record_response(
    ctx: Context, handle: str, response: str, data: dict[str, Any]
) -> dict[str, Any]:
    action = memory_repo.get_action(ctx.db, handle)
    if response == "seen" and action is not None and action["important"]:
        appointments.acknowledge(ctx, handle)
        return {"message": "Response recorded.", "action": handle}
    outcome = OWNER_OUTCOMES.get(response)
    if outcome is None:
        answer = data.get("answer")
        if not isinstance(answer, str) or not answer.strip() or len(answer) > OUTCOME_MAX:
            raise ChamberlainError(
                ErrorCode.REQUEST_INVALID, f"Give an answer of up to {OUTCOME_MAX} characters."
            )
        outcome = answer
    version = data.get("version")
    if type(version) is not int:
        raise ChamberlainError(ErrorCode.REQUEST_INVALID, "Reopen the card before answering.")
    with transaction(ctx.db):
        if _action(ctx, handle) is None:
            raise ChamberlainError(
                ErrorCode.REQUEST_UNKNOWN_HANDLE, "This owner card is no longer open."
            )
        if _has_held_draft(ctx, handle):
            raise ChamberlainError(ErrorCode.REQUEST_INVALID, "Review the held draft on this card.")
        CardService(ctx.db, ctx.clock).finish_action(handle, version, outcome)
        ctx.services.audit.append(
            actor=confirm.ACTOR,
            kind=f"owner.action.{response}",
            subject=handle,
            summary="Owner response recorded in the viewer.",
        )
    return {"message": "Response recorded.", "action": handle}


def _has_held_draft(ctx: Context, action: str) -> bool:
    return any(grant.action == action for grant, _ in _active_drafts(ctx))
