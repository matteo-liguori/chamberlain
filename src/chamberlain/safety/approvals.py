"""The owner's approval: the grant operations behind the viewer's `/api/grants` and
`/api/owner` routes, and the viewer's token.

`chamberlain viewer` creates the token with `create_token`; the viewer's one gate checks the
token, the Origin and the rest before a route calls the functions below. The token is never
returned, logged or audited. No tool handler imports this module and no CLI command activates a
grant: the owner's click in the viewer is the only way a permission becomes active.
"""

import contextlib
import hmac
import json
import re
import secrets
import stat
import sys
from collections.abc import Callable, Iterable, Mapping
from dataclasses import asdict
from datetime import timedelta
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from chamberlain.app.context import Context
from chamberlain.domain.canonical import canonical_json, content_hash
from chamberlain.domain.grants import (
    ConfirmedVia,
    GrantKind,
    GrantState,
    Requirement,
    StandingScope,
)
from chamberlain.domain.intents import IntentKind
from chamberlain.domain.timefmt import ts
from chamberlain.limits import ONE_OFF_GRANT_DAYS, OUTSIDE_PROMPT_MAX
from chamberlain.safety.grants import GrantService
from chamberlain.safety.policy import click_reason, recipients_of
from chamberlain.schema.base import OUTSIDE_SOURCE
from chamberlain.schema.errors import ChamberlainError, ErrorCode
from chamberlain.store.db import transaction
from chamberlain.store.migrate import stamp
from chamberlain.writes import repo
from chamberlain.writes.held import send_approved
from chamberlain.writes.models import GrantRow, OperationRow, WritePolicy
from chamberlain.writes.render import describe_intent, describe_scope

ACTOR = "human:viewer"

TOKEN_FILE = "viewer.token"
"""The viewer token's file in `run/` ."""
TOKEN_BYTES = 32
_TOKEN_CHARS = -(-TOKEN_BYTES * 4 // 3)  # what `secrets.token_urlsafe(TOKEN_BYTES)` is long
_TOKEN_SHAPE = re.compile(rf"^[A-Za-z0-9_-]{{{_TOKEN_CHARS}}}$")


def create_token(data_root: Path, *, restrict: Callable[[Path], None] | None = None) -> str:
    """A fresh viewer token, kept in memory by the caller and in `run/viewer.token` .

    The file is written to a sibling and renamed into place, so a reader never sees a
    half-written token. `restrict` limits the `run` folder to the current user before the
    token is written (the viewer passes `private_directory`, which uses an ACL on Windows,
    where `chmod` does nothing). The file keeps its name and place, so readers are unchanged.
    """
    token = secrets.token_urlsafe(TOKEN_BYTES)
    run = data_root / "run"
    run.mkdir(parents=True, exist_ok=True)
    if restrict is not None:
        restrict(run)
    target = run / TOKEN_FILE
    partial = run / (TOKEN_FILE + ".partial")
    partial.write_text(token, encoding="utf-8")
    with contextlib.suppress(OSError):
        partial.chmod(stat.S_IRUSR | stat.S_IWUSR)
    partial.replace(target)
    return token


def resume_token(data_root: Path, *, restrict: Callable[[Path], None] | None = None) -> str | None:
    """The token of the viewer being replaced, or None unless `run/viewer.token` is the file
    `create_token` wrote: a plain file of the one shape, private to the user where the platform
    has file modes. The replacement viewer reuses it so the open window keeps working."""
    target = data_root / "run" / TOKEN_FILE
    try:
        if target.is_symlink() or not target.is_file():
            return None
        if sys.platform != "win32" and target.stat().st_mode & 0o077:
            return None
        token = target.read_text(encoding="utf-8")
    except (OSError, ValueError):
        return None
    if _TOKEN_SHAPE.match(token) is None:
        return None
    if restrict is not None:
        restrict(target.parent)
    return token


def _grant_json(grant: GrantRow) -> dict[str, Any]:
    return {
        "handle": grant.handle,
        "kind": grant.kind.value,
        "state": grant.state.value,
        "title": grant.title,
        "requirement": grant.requirement.value,
        "source": grant.source_id,
        "sources": sorted(grant.scope.all_sources() if grant.scope else {grant.source_id}),
        "content_sha256": grant.content_sha256,
        "proposed_at": grant.proposed_at.isoformat(),
        "granted_at": None if grant.granted_at is None else grant.granted_at.isoformat(),
        "expires_at": None if grant.expires_at is None else grant.expires_at.isoformat(),
        "held_for_owner": grant.is_held,
    }


def grant_action(
    ctx: Context, handle: str, action: str, data: Mapping[str, Any], policy: WritePolicy | None
) -> dict[str, Any]:
    """`POST /api/grants/{handle}/confirm|decline|revoke|edit`; the reply is the grant."""
    if action == "confirm":
        grant = confirm_grant(ctx, handle, data)
        sent = send_approved(ctx, grant, policy)
        if sent is not None:
            # The approved send went (or was tried) in this request: show its result.
            return _grant_json(_grant(ctx, handle)) | {"send": asdict(sent)}
    elif action == "decline":
        grant = decline_grant(ctx, handle)
    elif action == "edit":
        grant = edit_prompt(ctx, handle, data)
    else:
        grant = revoke_grant(ctx, handle)
    return _grant_json(grant)


# --- the operations (plain functions; tests call them directly) -------------------


def list_grants(ctx: Context, states: Iterable[str] = ()) -> list[dict[str, Any]]:
    """`GET /api/grants?state=`."""
    try:
        wanted = [GrantState(state) for state in states] or list(GrantState)
    except ValueError:
        raise ChamberlainError(ErrorCode.REQUEST_INVALID, "Unknown state.", field="state") from None
    return [_grant_json(grant) for grant in repo.grants_in_states(ctx.db, wanted)]


def grant_detail(ctx: Context, handle: str) -> dict[str, Any]:
    """`GET /api/grants/{handle}`: exactly what would be authorised, with its hash."""
    grant = _grant(ctx, handle)
    detail = _grant_json(grant)
    if grant.scope is not None and grant.scope.outside:
        titled = ctx.db.execute(
            "SELECT title FROM cards WHERE handle = ?", (grant.scope.card,)
        ).fetchone()
        return detail | {
            "prompt": grant.scope.outside_prompt(grant.granted_at),
            "card_title": None if titled is None else titled["title"],
        }
    if grant.requirement is Requirement.HUMAN_CONFIRMATION:
        detail["why_a_click"] = click_reason()
    if grant.scope is not None:
        detail["scope"] = json.loads(grant.scope.model_dump_json(exclude_none=True))
        detail["rendered"] = describe_scope(grant.scope)
        return detail
    shown = next(reversed(_stored_writes(ctx, grant)), None)
    if shown is not None:
        intent = shown.intent()
        detail["operation"] = shown.handle
        detail["intent"] = json.loads(shown.intent_json or "{}")
        detail["rendered"] = describe_intent(intent, limit=None, refs=shown.refs())[0]
        if intent.kind is IntentKind.MAIL_SEND and grant.state is GrantState.PROPOSED:
            detail["rendered"] = (
                "Confirming sends this message at once, exactly as shown.\n\n" + detail["rendered"]
            )
    elif grant.confirmed_via == "import":
        detail["rendered"] = _imported_wording(ctx, grant)
    return detail


def _stored_writes(ctx: Context, grant: GrantRow) -> list[OperationRow]:
    """The stored writes a one-off was made for; an old outside action record is not one."""
    return [
        op
        for op in repo.operations_by_hash(ctx.db, grant.source_id, grant.content_sha256)
        if op.intent_json is not None and op.kind is not IntentKind.OUTSIDE_ACTION
    ]


def _imported_wording(ctx: Context, grant: GrantRow) -> str:
    """An approval carried over from the old harness: its own recorded wording."""
    rows = ctx.db.execute(
        "SELECT e.text FROM evidence e JOIN evidence_refs r ON r.evidence = e.handle "
        "WHERE r.owner_kind = 'grant' AND r.owner = ? ORDER BY e.created_at",
        (grant.handle,),
    ).fetchall()
    said = "\n".join(str(row[0])[:1000] for row in rows[:5])
    head = "Carried over from the old harness."
    return f"{head} What you approved there:\n{said}" if said else f"{head} {grant.title}."


def _grant(ctx: Context, handle: str) -> GrantRow:
    grant = repo.get_grant(ctx.db, handle)
    if grant is None:
        raise ChamberlainError(ErrorCode.REQUEST_UNKNOWN_HANDLE, "There is no such grant.")
    return grant


def check_content(ctx: Context, grant: GrantRow, shown: object) -> None:
    """The owner saw exactly what is stored, or nothing is approved."""
    if (
        not isinstance(shown, str)
        or not shown.isascii()
        or not hmac.compare_digest(shown, grant.content_sha256)
    ):
        ctx.services.audit.append(
            actor=ACTOR,
            kind="confirm.rejected",
            subject=grant.handle,
            summary="Confirmation refused: the content hash differs.",
        )
        raise ChamberlainError(
            ErrorCode.GRANT_CONTENT_MISMATCH, "What you saw is not what is stored; reopen it."
        )


def confirm_grant(ctx: Context, handle: str, data: Mapping[str, Any]) -> GrantRow:
    """`POST .../confirm`: activates only if the owner saw exactly what is granted. With a
    `prompt`, the owner's edited text is what gets confirmed."""
    grant = _grant(ctx, handle)
    check_content(ctx, grant, data.get("content_sha256"))
    if "prompt" in data:
        _take_owner_text(ctx, grant, data)
    return activate(ctx, handle, _named_recipients(ctx, grant))


# --- the owner's own prompts for work outside Chamberlain ---------------------------


def write_prompt(ctx: Context, data: Mapping[str, Any]) -> dict[str, Any]:
    """`POST /api/grants`: the owner writes one permission; it is in force at once."""
    scope = _prompt_scope(data, None)
    with transaction(ctx.db):
        return _grant_json(activate(ctx, _owner_grant(ctx, scope, None).handle))


def edit_prompt(ctx: Context, handle: str, data: Mapping[str, Any]) -> GrantRow:
    """`POST .../edit`: the owner's new text replaces a permission in force. A permission in
    force never changes, so a new one supersedes it."""
    old = _grant(ctx, handle)
    check_content(ctx, old, data.get("content_sha256"))
    if old.state is not GrantState.ACTIVE or old.scope is None or not old.scope.outside:
        raise ChamberlainError(ErrorCode.GRANT_NOT_ACTIVE, "Only a prompt in force can be edited.")
    scope = _prompt_scope(data, old.scope)
    with transaction(ctx.db):
        return activate(ctx, _owner_grant(ctx, scope, old.handle).handle)


def _owner_grant(ctx: Context, scope: StandingScope, supersedes: str | None) -> GrantRow:
    grants = GrantService(ctx.db, ctx.clock, ctx.services.audit)
    return grants.propose_standing(scope, card=scope.card, supersedes=supersedes, actor=ACTOR)


def _prompt_scope(data: Mapping[str, Any], old: StandingScope | None) -> StandingScope:
    title = data.get("title")
    try:
        return StandingScope(
            source=OUTSIDE_SOURCE,
            intent_kinds=frozenset({IntentKind.OUTSIDE_ACTION}),
            title=title.strip() if isinstance(title, str) else "",
            prompt=data.get("prompt"),
            card=None if old is None else old.card,
        )
    except ValidationError:
        raise ChamberlainError(
            ErrorCode.REQUEST_INVALID,
            f"Give it a name (up to 80 characters) and say what the agent may do (up to "
            f"{OUTSIDE_PROMPT_MAX:,}).",
        ) from None


def _take_owner_text(ctx: Context, grant: GrantRow, data: Mapping[str, Any]) -> None:
    """Put the owner's edited text on the agent's draft, before it is confirmed."""
    if grant.scope is None or not grant.scope.outside:
        raise ChamberlainError(ErrorCode.REQUEST_INVALID, "Only a prompt can be edited.")
    scope = _prompt_scope(data, grant.scope)
    sha = content_hash(scope)
    with transaction(ctx.db):
        if not repo.update_grant(
            ctx.db,
            grant.handle,
            GrantState.PROPOSED,
            scope_json=canonical_json(scope),
            content_sha256=sha,
            title=scope.title,
            summary=(scope.prompt or "")[:300],
        ):
            raise ChamberlainError(ErrorCode.GRANT_NOT_ACTIVE, "That proposal has ended.")
        ctx.services.audit.append(
            actor=ACTOR,
            kind="grant.edited",
            subject=grant.handle,
            summary="The owner's text for a proposed permission, before confirming it.",
            payload_sha256=sha,
        )


def activate(ctx: Context, handle: str, recipients: Iterable[str] = ()) -> GrantRow:
    """`proposed -> active`, confirmed by the owner in the viewer. A one-off lasts a few days;
    a standing permission lasts until it is revoked. The addresses it names become known."""
    grants = GrantService(ctx.db, ctx.clock, ctx.services.audit)
    now = ctx.clock.now()
    with transaction(ctx.db):
        grant = grants.get(handle)
        if grant.state is GrantState.ACTIVE:
            return grant
        if grant.state is not GrantState.PROPOSED:
            raise ChamberlainError(ErrorCode.GRANT_NOT_ACTIVE, "That proposal has ended.")
        if not grants.sweep_one(grant, now):
            one_off = grant.kind is GrantKind.ONE_OFF
            moved = repo.update_grant(
                ctx.db,
                grant.handle,
                GrantState.PROPOSED,
                state=GrantState.ACTIVE.value,
                confirmed_via=ConfirmedVia.HUMAN_VIEWER.value,
                granted_at=ts(now),
                expires_at=ts(now + timedelta(days=ONE_OFF_GRANT_DAYS)) if one_off else None,
            )
            if not moved:
                raise ChamberlainError(ErrorCode.GRANT_NOT_ACTIVE, "That proposal changed.")
            ctx.services.audit.append(
                actor=ACTOR,
                kind="grant.activated",
                subject=grant.handle,
                summary=f"{grant.kind.value} grant confirmed by the owner in the viewer.",
                payload_sha256=grant.content_sha256,
            )
            covered = grant.scope.all_sources() if grant.scope else {grant.source_id}
            for source in sorted(covered):
                for address in recipients:
                    repo.add_known_recipient(
                        ctx.db, source, address.lower(), grant.handle, stamp(ctx.clock)
                    )
            old = None if grant.supersedes is None else repo.get_grant(ctx.db, grant.supersedes)
            if old is not None and old.state is GrantState.ACTIVE:
                grants.end(old, GrantState.REVOKED, actor=ACTOR, reason="superseded")
            return grants.get(grant.handle)
    # The lapse and cancellation must commit before reporting the refusal.
    raise ChamberlainError(ErrorCode.GRANT_NOT_ACTIVE, "That proposal has lapsed.")


def _named_recipients(ctx: Context, grant: GrantRow) -> frozenset[str]:
    """Addresses a confirmed grant names; they become known."""
    if grant.scope is not None:
        return frozenset(grant.scope.recipients)
    for op in _stored_writes(ctx, grant):
        return recipients_of(op.intent())
    return frozenset()


def decline_grant(ctx: Context, handle: str) -> GrantRow:
    """`POST .../decline`: `proposed -> declined`."""
    return GrantService(ctx.db, ctx.clock, ctx.services.audit).decline(handle, actor=ACTOR)


def revoke_grant(ctx: Context, handle: str) -> GrantRow:
    """`POST .../revoke`: `active -> revoked`."""
    grant = _grant(ctx, handle)
    if grant.state is not GrantState.ACTIVE:
        raise ChamberlainError(ErrorCode.GRANT_NOT_ACTIVE, "Only a live grant can be revoked.")
    return GrantService(ctx.db, ctx.clock, ctx.services.audit).revoke(handle, actor=ACTOR)
