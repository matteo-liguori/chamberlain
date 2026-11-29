"""Pending mail that left the mailbox is cleared, so it cannot come back every pass (A-31).

Mail deleted or moved out of the scanned folders can never be decided. Every pending message is
looked up by its Message-ID about once a day. A message found is stamped as seen
(`refs.last_seen_at`). One that has not been seen for `MAIL_GONE_AFTER`, and is missing
again now, is decided as `dismissed`. A source whose folders did not all sync, or whose
search was not whole, changes nothing: silence proves nothing.
"""

import logging
from datetime import timedelta

from chamberlain.app.context import Context
from chamberlain.attention import repo
from chamberlain.attention.tuning import MAIL_GONE_AFTER, MAIL_GONE_LOOKUPS, MAIL_SKIPPED_ROLES
from chamberlain.domain.mail import MailQuery
from chamberlain.domain.timefmt import ts
from chamberlain.memory import repo as memory_repo
from chamberlain.schema.safelog import log_failure
from chamberlain.store.db import transaction
from chamberlain.store.migrate import stamp

log = logging.getLogger("chamberlain.attention")

GONE_SESSION = "harness: no longer in the mailbox"
"""Recorded as the deciding session of a message cleared as gone."""
_LOOK_EVERY = timedelta(hours=24)


def clear_gone(ctx: Context) -> None:
    """Look up each source's pending mail; dismiss what has stayed gone."""
    unsynced = {source for source, _ in repo.sync_failures(ctx.db)}
    for source in ctx.sources.daily_mail():
        if source in unsynced:
            continue
        try:
            _clear(ctx, source)
        except Exception:
            log_failure(log, "checking for vanished mail failed for %s", source)


def _clear(ctx: Context, source: str) -> None:
    now = ctx.clock.now()
    rows = ctx.db.execute(
        "SELECT s.seq, s.handle, r.internet_message_id AS imid, "
        "COALESCE(r.last_seen_at, s.first_seen_at) AS seen FROM mail_seen s "
        "LEFT JOIN refs r ON r.handle = s.handle "
        "WHERE s.source_id = ? AND s.triaged = 0 AND r.internet_message_id IS NOT NULL "
        "AND COALESCE(r.last_seen_at, s.first_seen_at) <= ? ORDER BY seen LIMIT ?",
        (source, ts(now - _LOOK_EVERY), MAIL_GONE_LOOKUPS),
    ).fetchall()
    if not rows:
        return
    port = ctx.sources.mail_port(source)
    scanned = {f.id for f in port.folders(source) if f.role not in MAIL_SKIPPED_ROLES}
    found: list[str] = []
    gone: list[int] = []
    for row in rows:
        page = port.search(source, MailQuery(internet_message_id=row["imid"], limit=5))
        if page.gaps:
            return  # not read in full: nothing is concluded
        if any(item.folder_id in scanned for item in page.items):
            found.append(row["handle"])
        elif row["seen"] <= ts(now - MAIL_GONE_AFTER):
            gone.append(row["seq"])
    with transaction(ctx.db):
        for handle in found:
            memory_repo.touch_ref(ctx.db, handle, None, stamp(ctx.clock))
        for seq in gone:
            ctx.db.execute(
                "UPDATE mail_seen SET triaged = 1, deferred = 0, disposition = 'dismissed', "
                "decided_at = ?, decided_session = ? WHERE seq = ? AND triaged = 0",
                (stamp(ctx.clock), GONE_SESSION, seq),
            )
