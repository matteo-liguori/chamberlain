"""One quiet permission tidy snapshot per G-27 interval."""

from datetime import timedelta

from chamberlain.app.context import Context
from chamberlain.attention import inbox
from chamberlain.attention.detectors.operations import grant_tidy_due
from chamberlain.attention.models import DetectorInput, EventAttrs, PermissionUse
from chamberlain.domain.events import EventKind
from chamberlain.domain.grants import GrantState
from chamberlain.domain.timefmt import parse, ts
from chamberlain.limits import GRANT_TIDY_DAYS
from chamberlain.memory.repo import open_permission_actions
from chamberlain.store.db import transaction
from chamberlain.store.schema import GRANT_TIDY_KEY, get_state, set_state
from chamberlain.writes.repo import grant_uses_in_window, grants_in_states
from chamberlain.writes.tidy_kept import kept_recently

_KEY = GRANT_TIDY_KEY
_INTERVAL = timedelta(days=GRANT_TIDY_DAYS)
_KIND = EventKind.GRANT_TIDY_DUE


def raise_when_due(ctx: Context) -> None:
    """Start the clock on the first tick. If the machine was off, take one recent snapshot."""
    now = ctx.clock.now()
    with transaction(ctx.db):
        last = get_state(ctx.db, _KEY)
        if last is not None and now < parse(last) + _INTERVAL:
            return
        set_state(ctx.db, ctx.clock, _KEY, ts(now))
        if last is None:
            return
        grants = [
            g
            for g in grants_in_states(ctx.db, (GrantState.ACTIVE,))
            if g.in_force(now)
            and not kept_recently(ctx, g.handle)  # the owner chose Keep lately
            and not (g.scope and g.scope.outside)  # its use is not seen, so never "unused"
        ]
        since, until = ts(now - _INTERVAL), ts(now)
        counts = grant_uses_in_window(ctx.db, (g.handle for g in grants), since, until)
        pending = {row["permission_grant"] for row in open_permission_actions(ctx.db)}
        usage = tuple(
            PermissionUse(
                grant=g.handle,
                title=g.title,
                card=g.card,
                uses=counts.get(g.handle, 0),
                already_suggested=g.handle in pending,
            )
            for g in sorted(grants, key=lambda g: (g.title.casefold(), g.handle))
        )
        data = DetectorInput(
            now, grant_tidy=EventAttrs(permissions=usage, since=since, until=until)
        )
        inbox.reconcile(ctx.db, ctx.clock, grant_tidy_due(data), evaluated=frozenset({_KIND}))
