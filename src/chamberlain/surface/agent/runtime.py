"""Desktop actions at the viewer and operating-system tick entry points."""

import logging
from threading import Thread

from chamberlain.app.context import Context
from chamberlain.dataroot import checkout_root
from chamberlain.runs.plan import report_zone
from chamberlain.schema.errors import ChamberlainError
from chamberlain.schema.safelog import log_failure
from chamberlain.surface.agent.codex import CodexAdapter
from chamberlain.surface.agent.days import DayChats

log = logging.getLogger(__name__)


def show_desktop() -> None:
    if checkout_root() is None:
        return

    def start() -> None:
        try:
            CodexAdapter().ensure_app()
        except ChamberlainError:
            log_failure(log, "starting the Codex desktop for the viewer failed")

    Thread(target=start, name="chamberlain-codex-desktop", daemon=True).start()


def archive_expired(ctx: Context) -> None:
    if ctx.rehearsal or ctx.agent == "claude":
        return
    try:
        DayChats(checkout_root(), CodexAdapter()).archive_expired(ctx, report_zone(ctx))
    except ChamberlainError:
        log_failure(log, "archiving expired Chamberlain chats failed")
