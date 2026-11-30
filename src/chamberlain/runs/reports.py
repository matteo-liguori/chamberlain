"""A run's written output, kept as an artifact the run owns, with a lifetime.

Contract: docs/contracts/06-memory.md (M-4: a run owns artifacts; M-10: the hold ends with
the run row, or the artifact's own `expires_at` ends it first). No report is a loose file:
the bytes live in the content-addressed store, are hash-checked on every read, and the
sweeper deletes them. The scheduled agent keeps its own report with `keep(owner=run_...)`;
the harness stores one only when a run ended without any.

The newest text wins (`report_keep`): a report kept under a run releases the run's earlier ones.
The daily report lives under its first started pass until a later day starts.
"""

from dataclasses import dataclass

from chamberlain.app.context import Context, Handler, Result
from chamberlain.domain.artifacts import REPORT_OUTLINE_FILENAME, ArtifactKind
from chamberlain.domain.handles import HandleKind, handle_kind
from chamberlain.review import findings as review_findings
from chamberlain.runs import repo
from chamberlain.runs.models import RunRow, RunState
from chamberlain.runs.read_state import stage_report_reads
from chamberlain.runs.template import load_template
from chamberlain.runs.tuning import REPORT_HOURS
from chamberlain.schema.errors import ChamberlainError, ErrorCode
from chamberlain.schema.tools import KeepKind, KeepRequest, KeepResponse
from chamberlain.store.db import transaction
from chamberlain.store.migrate import stamp

REPORT_MAX_BYTES = 20_000


@dataclass(frozen=True)
class Report:
    handle: str
    text: str
    media_type: str
    filename: str | None


def store_report(ctx: Context, run: str, text: str) -> str | None:
    """Keep `text` as the run's report unless it already has one. Returns the artifact handle."""
    existing = repo.report_handles(ctx.db, run)
    if existing:
        return existing[0]
    row = repo.get_run(ctx.db, run)
    if row is None:
        return None
    data = text.encode("utf-8")[:REPORT_MAX_BYTES]
    kept = ctx.services.artifacts.keep_bytes(
        data=data,
        kind=ArtifactKind.TEXT,
        owner=run,
        reason=f"Report of the {row.schedule} pass for {row.day}",
        filename=f"report-{row.schedule}-{row.day}.txt",
        media_type="text/plain",
        expires_in_hours=REPORT_HOURS,
    )
    return kept.handle


def read_reports(ctx: Context, run: str) -> list[Report]:
    """The run's readable reports, oldest first. An expired or damaged one is left out."""
    found: list[Report] = []
    for handle in repo.report_handles(ctx.db, run):
        try:
            info = ctx.services.artifacts.info(handle)
            data = ctx.services.artifacts.read_bytes(handle)
        except ChamberlainError:
            continue
        found.append(
            Report(
                handle=handle,
                text=data.decode("utf-8", errors="replace"),
                media_type=info.media_type,
                filename=info.filename,
            )
        )
    return found


def _refuse_closed_report(ctx: Context, row: RunRow) -> None:
    """A daily report takes text only at the current owner's handle."""
    live = repo.live_run(ctx.db)
    if row.report_day is not None:
        if live is not None and live.handle == row.handle:
            return
    else:
        if row.state is RunState.DUE and load_template(ctx.data_root)[0].version == 2:
            raise ChamberlainError(
                ErrorCode.ARTIFACT_OWNER_ENDED,
                "The daily report owner is set when a scheduled pass starts.",
                fix="Use the owner named in the pass's report outline.",
                field="owner",
            )
        if row.state in (RunState.DUE, RunState.RUNNING) or (
            live is not None and live.handle == row.handle
        ):
            return
    if live is not None:
        fix = f"Change the live report instead: keep the new text under {live.handle}."
    elif row.report_day is not None:
        fix = "Use the owner named in the current pass's report outline."
    else:
        fix = "No report is live while the next pass is worked; that pass writes its own."
    if row.report_owner and row.report_owner != row.handle and live is not None:
        message = "This pass uses the daily report's owner."
    elif row.report_day is not None:
        message = "This report is frozen because a later day's first pass has started."
    else:
        message = "This report is frozen because a later pass has started."
    raise ChamberlainError(
        ErrorCode.ARTIFACT_OWNER_ENDED,
        message,
        fix=fix,
        field="owner",
    )


def report_keep(inner: Handler) -> Handler:
    """Wrap the `keep` handler: a report kept under a run replaces the run's earlier ones."""

    def keep(ctx: Context, request: KeepRequest) -> Result:
        is_report = (
            request.kind is KeepKind.ARTIFACT
            and request.owner is not None
            and handle_kind(request.owner) is HandleKind.RUN
            and request.filename != REPORT_OUTLINE_FILENAME
        )
        if not is_report:
            return inner(ctx, request)
        assert request.owner is not None
        with transaction(ctx.db):
            row = repo.get_run(ctx.db, request.owner)
            if row is None:
                return inner(ctx, request)  # the store reports an unknown owner
            _refuse_closed_report(ctx, row)
            earlier = repo.report_handles(ctx.db, request.owner)
            result = inner(ctx, request)
            assert isinstance(result.data, KeepResponse)
            kept = result.data.handle
            pass_run = None
            if row.report_day is not None:
                pass_run = repo.record_report_update(
                    ctx.db, row.handle, kept, stamp(ctx.clock), ctx.session
                )
            elif row.state is RunState.RUNNING and row.session == ctx.session and not earlier:
                pass_run = row.handle
            if pass_run is not None and ctx.session is not None:
                if row.report_day is not None:
                    offered = repo.take_review_offers(ctx.db, pass_run, ctx.session)
                    review_findings.mark_reported(ctx, offered)
                stage_report_reads(ctx, pass_run, ctx.session)
            for handle in earlier:
                if handle != kept:
                    ctx.services.artifacts.release(handle, request.owner)
            return result

    return keep
