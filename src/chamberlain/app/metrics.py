"""`doctor --metrics`: every fixed key of the metrics reply.

Memory supplies the storage figures (`memory.metrics`); the rest are plain reads of
other tracks' tables (S-3) and of the audit log. Nothing here writes.
"""

from datetime import timedelta

from chamberlain.app.context import Context
from chamberlain.attention.overrides import effective_rules
from chamberlain.domain.timefmt import ts
from chamberlain.memory.metrics import memory_metrics
from chamberlain.schema.tools import Metrics
from chamberlain.writes import tool_calls
from chamberlain.writes.repo import permission_metric_counts

REPLY_WINDOW_DAYS = 7


def largest_reply_chars(ctx: Context) -> int:
    """The largest reply any tool call produced in the last seven days (`tool_calls`)."""
    since = ts(ctx.clock.now() - timedelta(days=REPLY_WINDOW_DAYS))
    return max((call["reply_chars"] for call in tool_calls.calls_since(ctx.db, since)), default=0)


def guidance_total_chars(ctx: Context) -> int:
    """The text of every rule in force, owner patches applied."""
    return sum(len(rule.text) for rule in effective_rules(ctx))


def collect_metrics(ctx: Context) -> Metrics:
    """Collect the fixed metrics from a read-only pass."""
    stored = memory_metrics(ctx.db, ctx.clock, ctx.data_root)
    uncertain, active, waiting = permission_metric_counts(ctx.db)
    return stored.model_copy(
        update={
            "largest_reply_chars_7d": largest_reply_chars(ctx),
            "guidance_total_chars": guidance_total_chars(ctx),
            "uncertain_operations": uncertain,
            "grants_active": active,
            "grants_awaiting_human": waiting,
        }
    )
