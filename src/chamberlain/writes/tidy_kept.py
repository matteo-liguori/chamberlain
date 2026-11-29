"""When the owner last chose Keep for a standing permission (G-27). Kept small and free of the
write engine, so the attention tick can read it without importing the engine."""

from datetime import timedelta

from chamberlain.app.context import Context
from chamberlain.domain.timefmt import parse
from chamberlain.writes import repo

KEPT_KIND = "grant.tidy_kept"
KEPT_QUIET = timedelta(days=60)
"""After the owner keeps a permission, it is not put before them for removal for this long."""


def kept_recently(ctx: Context, grant_handle: str) -> bool:
    """Did the owner choose Keep for this permission within `KEPT_QUIET`? The audit row of that
    choice holds the time. The tidy-up skips such a permission."""
    kept = repo.last_audit_at(ctx.db, KEPT_KIND, grant_handle)
    return kept is not None and ctx.clock.now() - parse(kept) < KEPT_QUIET
