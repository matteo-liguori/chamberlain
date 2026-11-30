"""What a pass has to do, from the store alone, and so how it is staged.

Contract: docs/contracts/07-attention.md (Staged passes). The tick has already synced the mail
and run the detectors, so this reads only stored rows: open events, mail waiting for a decision,
and what the last source checks said. It asks no provider.

Upkeep (card rotation, calendar labels) is raised only when a scheduled pass starts. It is added
to the plan of a pass that runs anyway (`plan_for`) but never counts as work, so it never wakes an
agent.

A pass is skipped with nothing to do (`nothing_new`) only when every check below is clean. Anything
unclear counts as work: the pass runs.
"""

from collections import Counter

from chamberlain.app.context import Context
from chamberlain.attention import repo as attention_repo
from chamberlain.attention.tuning import RERAISE_AT_PASS
from chamberlain.domain.capabilities import HealthState
from chamberlain.domain.timefmt import parse
from chamberlain.memory import rotation
from chamberlain.runs import repo
from chamberlain.runs import stages as st
from chamberlain.runs.models import RunRow, RunState
from chamberlain.runs.plan import report_zone
from chamberlain.runs.template import load_template
from chamberlain.runs.tuning import (
    MAIL_BATCH,
    SMALL_PASS,
    SOURCE_CHECKED_MAX,
    SOURCE_FRESH_MAX,
)
from chamberlain.schema.tools import StageName
from chamberlain.store.migrate import stamp

_ANSWERS_ARE_INFORMATION = "complex_"
"""A handled owner answer whose reason starts so is not offered again at a new pass."""
_OWNER_WORDS = frozenset({"user.note", "owner.action_answered"})


def open_items(ctx: Context) -> tuple[dict[StageName, Counter[str]], int]:
    """The items a pass would be offered, by stage and kind, and the messages waiting.

    Live events count; so do handled events of the kinds a new scheduled pass offers again while
    their condition holds (`RERAISE_AT_PASS`). Upkeep events (`stages.UPKEEP`) never count: see
    `plan_for`. New mail counts as messages, not as the
    `mail.new_unmatched` events that stand for them. The pass's own events are left out.
    """
    reraised = {k.value for k in RERAISE_AT_PASS}
    counts: dict[StageName, Counter[str]] = {stage: Counter() for stage in st.STAGES}
    events = list(attention_repo.live_events(ctx.db))
    for event in attention_repo.handled_by_key(ctx.db).values():
        reason = event.attrs.reason or ""
        if event.kind.value in reraised and not reason.startswith(_ANSWERS_ARE_INFORMATION):
            events.append(event)
    for event in events:
        kind = event.kind.value
        if kind in st.BOOKKEEPING or kind in st.UPKEEP or kind == "mail.new_unmatched":
            continue
        counts[st.stage_of(kind)][kind] += 1
    mail = attention_repo.untriaged_mail(ctx.db)
    if mail:
        counts["mail"]["mail.new_unmatched"] = mail
    return counts, mail


def _owner_spoke(counts: dict[StageName, Counter[str]]) -> bool:
    return any(counts[stage][kind] for stage in st.STAGES for kind in _OWNER_WORDS)


def sources_trusted(ctx: Context) -> bool:
    """Every source has said, recently, that it is fine and how fresh it is. A profile with no
    source, a failed or stale one, an unsynced folder or held-back old mail is not trusted."""
    ids = ctx.sources.daily_source_ids()
    if not ids:
        return False
    now = ctx.clock.now()
    rows = attention_repo.health_rows(ctx.db)
    for source in ids:
        row = rows.get(source)
        if (
            row is None
            or row.state is not HealthState.OK
            or row.fresh_as_of is None
            or now - parse(row.checked_at) > SOURCE_CHECKED_MAX
            or now - parse(row.fresh_as_of) > SOURCE_FRESH_MAX
        ):
            return False
    return not attention_repo.sync_failures(ctx.db) and not attention_repo.mail_held(ctx.db)


def owns_the_day(ctx: Context) -> bool:
    """An earlier pass has already started today and owns the daily report. The first pass of a
    day freezes yesterday's report and owns today's, so it is never skipped. A profile that still
    keeps one report per pass has no such owner: its passes are never skipped either."""
    if load_template(ctx.data_root)[0].version != 2:
        return False
    day = ctx.clock.now().astimezone(report_zone(ctx)).date().isoformat()
    return repo.daily_report_owner(ctx.db, day) is not None


def nothing_new(ctx: Context) -> bool:
    """True when this pass would find nothing: no open item of any kind, the owner has said
    nothing, a pass has already started today and every source is vouched for."""
    counts, _ = open_items(ctx)
    since = repo.latest_start(ctx.db)
    return (
        not any(counts[stage] for stage in st.STAGES)
        and not _owner_spoke(counts)
        and not (since and attention_repo.owner_answers(ctx.db, since))
        and owns_the_day(ctx)
        and sources_trusted(ctx)
    )


def plan_for(ctx: Context, *, inline: bool = False) -> st.Plan:
    """The turns of this pass, from what is open now."""
    counts, mail = open_items(ctx)
    cards = rotation.pass_size(ctx.db)
    return st.build_plan(
        counts,
        mail,
        small=SMALL_PASS,
        batch=MAIL_BATCH,
        inline=inline,
        upkeep=Counter({"card.rotation_due": cards}) if cards else None,
    )


def record_nothing_new(ctx: Context, run: RunRow) -> None:
    """End a pass that has nothing to do as a normal finished one: it never started a session, so
    it has no start time, which keeps it from holding back a later pass or a retry. It joins
    today's daily report so the live report stays as it is. The caller holds the transaction."""
    owner = repo.daily_report_owner(
        ctx.db, ctx.clock.now().astimezone(report_zone(ctx)).date().isoformat()
    )
    assert owner is not None
    assert owner.report_day is not None
    repo.link_daily_report(
        ctx.db,
        run.handle,
        day=owner.report_day,
        zone=owner.report_zone or report_zone(ctx).key,
        owner=owner.handle,
    )
    repo.set_run_state(ctx.db, run.handle, RunState.FINISHED.value, finished_at=stamp(ctx.clock))
