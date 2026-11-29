"""Owner decisions on the agent's standing permission suggestions (G-27)."""

from datetime import timedelta
from typing import Any

from chamberlain.app.context import Context
from chamberlain.domain.grants import GrantState
from chamberlain.domain.timefmt import parse
from chamberlain.memory import repo as memory_repo
from chamberlain.memory.cards import CardService
from chamberlain.schema.errors import ChamberlainError, ErrorCode
from chamberlain.schema.tools import CardView
from chamberlain.store.db import transaction
from chamberlain.writes import repo
from chamberlain.writes.core import Engine

_VIEWER = "human:viewer"
KEPT_KIND = "grant.tidy_kept"
KEPT_QUIET = timedelta(days=60)
"""After the owner keeps a permission, it is not put before them for removal for this long."""


def kept_recently(ctx: Context, grant_handle: str) -> bool:
    """Did the owner choose Keep for this permission within `KEPT_QUIET`? The audit row of that
    choice holds the time. The tidy-up skips such a permission."""
    kept = repo.last_audit_at(ctx.db, KEPT_KIND, grant_handle)
    return kept is not None and ctx.clock.now() - parse(kept) < KEPT_QUIET


def suggest(ctx: Context, card: str, expected_version: int | None, grant_handle: str) -> CardView:
    """Only a live standing permission can be placed before the owner for removal."""
    with transaction(ctx.db):
        grant = Engine(ctx).grants.get(grant_handle)
        if not ctx.write_policy.standing_available(grant, ctx.clock.now()):
            raise ChamberlainError(
                ErrorCode.GRANT_NOT_ACTIVE, "That permission is no longer active."
            )
        if kept_recently(ctx, grant_handle):
            raise ChamberlainError(
                ErrorCode.REQUEST_INVALID,
                "The owner kept this permission within the last 60 days. Leave it for now.",
            )
        if grant.card is not None and grant.card != card:
            raise ChamberlainError(
                ErrorCode.REQUEST_INVALID, "Suggest removal on the card the permission belongs to."
            )
        if memory_repo.action_for_permission(ctx.db, grant_handle) is not None:
            raise ChamberlainError(
                ErrorCode.REQUEST_INVALID, "This permission is already waiting for the owner."
            )
        return CardService(ctx.db, ctx.clock).add_action(
            card,
            expected_version,
            title=f"Remove permission: {grant.title}?",
            due_at=None,
            snooze_until=None,
            for_owner=True,
            permission_grant=grant.handle,
        )


def pending(ctx: Context) -> list[dict[str, Any]]:
    """The viewer uses the permission's own title and summary, plus the held action handle."""
    result: list[dict[str, Any]] = []
    for row in memory_repo.open_permission_actions(ctx.db):
        grant = repo.get_grant(ctx.db, row["permission_grant"])
        if (
            grant is not None
            and grant.confirmed_standing
            and grant.state in (GrantState.ACTIVE, GrantState.SUSPENDED)
        ):
            result.append(
                {
                    "action": row["handle"],
                    "grant": grant.handle,
                    "title": grant.title,
                    "summary": grant.summary,
                }
            )
    return result


def decide(ctx: Context, action: str, *, remove: bool) -> None:
    """The authenticated owner resolves precisely the permission stored on this action."""
    with transaction(ctx.db):
        row = memory_repo.get_action(ctx.db, action)
        if row is None or row["state"] != "open" or not row["permission_grant"]:
            raise ChamberlainError(
                ErrorCode.REQUEST_INVALID, "That permission decision is no longer waiting."
            )
        grants = Engine(ctx).grants
        grant = grants.get(row["permission_grant"])
        if not grant.confirmed_standing or grant.state not in (
            GrantState.ACTIVE,
            GrantState.SUSPENDED,
        ):
            raise ChamberlainError(ErrorCode.GRANT_NOT_ACTIVE, "That permission has already ended.")
        if remove:
            grants.revoke(grant.handle, actor=_VIEWER)  # also finishes the linked action
        else:
            CardService(ctx.db, ctx.clock).finish_action(action, None, "Owner kept the permission.")
            ctx.services.audit.append(
                actor=_VIEWER,
                kind=KEPT_KIND,
                subject=grant.handle,
                summary="Owner kept a standing permission after a removal suggestion.",
                payload_sha256=grant.content_sha256,
            )
