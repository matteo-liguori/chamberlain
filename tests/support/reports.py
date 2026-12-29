"""A report put under a run directly, without a session's `keep` call."""

from chamberlain.app.context import Context
from chamberlain.domain.artifacts import ArtifactKind

REPORT_HOURS = 14 * 24


def store_report(ctx: Context, run: str, text: str) -> str:
    """Keep `text` as a report the run owns, for `REPORT_HOURS`. Returns the artifact handle."""
    kept = ctx.services.artifacts.keep_bytes(
        data=text.encode(),
        kind=ArtifactKind.TEXT,
        owner=run,
        reason="Report of a test pass",
        filename="report.txt",
        media_type="text/plain",
        expires_in_hours=REPORT_HOURS,
    )
    assert kept.handle is not None
    return kept.handle
