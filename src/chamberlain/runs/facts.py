"""Read the facts an agent needs when it writes the report (06-memory.md)."""

from collections import Counter
from dataclasses import dataclass
from datetime import timedelta
from functools import cached_property
from zoneinfo import ZoneInfo

from chamberlain.app.context import Context
from chamberlain.attention import delivery_check
from chamberlain.attention import repo as attention_repo
from chamberlain.domain.operations import MAY_HAVE_HAPPENED_STATES, OUTSIDE_STATE_WORDS
from chamberlain.domain.timefmt import parse
from chamberlain.memory import repo as memory_repo
from chamberlain.review import findings as review_findings
from chamberlain.runs import appointments
from chamberlain.runs import report_repo as repo
from chamberlain.runs.models import RunRow
from chamberlain.runs.repo import missed_runs_before, report_update, schedules
from chamberlain.runs.tuning import LATE_START
from chamberlain.store.migrate import stamp
from chamberlain.writes.rehearsal import list_intents

HEALTH_TEXT = {
    "stale": "its data may be out of date",
    "sign_in_needed": "it needs you to sign in again",
    "unavailable": "it could not be reached",
}
KIND_TEXT = {"mail.move": "moved", "mail.trash": "trashed", "mail.mark_read": "marked read"}
CATCHING_UP = timedelta(minutes=10)
_CHANGES = {
    "mail.send": "email send",
    "mail.draft_save": "draft save",
    "mail.draft_update": "draft update",
    "mail.draft_discard": "draft removal",
    "calendar.create": "calendar creation",
    "calendar.update": "calendar update",
    "calendar.delete": "calendar removal",
    "calendar.respond": "calendar invitation response",
}
_FILING = {
    "mail.move": "filed",
    "mail.trash": "trashed",
    "mail.mark_read": "read state changed",
}


def zone_of(ctx: Context, run: RunRow) -> ZoneInfo:
    if run.report_zone is not None:
        return ZoneInfo(run.report_zone)
    for schedule in schedules(ctx.db):
        if schedule.name == run.schedule:
            return ZoneInfo(schedule.zone)
    return ZoneInfo("UTC")


def when(value: str | None, zone: ZoneInfo) -> str:
    if not value:
        return "never"
    return parse(value).astimezone(zone).strftime("%a %d %b %H:%M")


def _one_line(text: str, cap: int = 200) -> str:
    squeezed = " ".join(text.split())
    return squeezed if len(squeezed) <= cap else squeezed[: cap - 1] + "…"


def mail_gap(source: repo.SourceFact) -> timedelta | None:
    if not (source.gap_from and source.gap_to):
        return None
    return parse(source.gap_to) - parse(source.gap_from)


def catching_up(source: repo.SourceFact) -> bool:
    """A mailbox a few minutes behind, to be checked again on the next pass."""
    gap = mail_gap(source)
    short = gap is None or gap <= CATCHING_UP
    return short and source.health in ("ok", "stale") and (source.health == "stale" or bool(gap))


class Facts:
    def __init__(self, ctx: Context, run: RunRow, zone: ZoneInfo) -> None:
        self.ctx = ctx
        self.run = run
        self.zone = zone
        self.now = stamp(ctx.clock)
        self.since = run.started_at or run.due_at
        self.sources = repo.source_facts(ctx.db, ctx.sources.test_only)
        self.sync_failures: dict[str, list[attention_repo.SyncFolder]] = {}
        if not ctx.rehearsal:
            for source, folder in attention_repo.sync_failures(ctx.db):
                self.sync_failures.setdefault(source, []).append(folder)
        self.checks = delivery_check.records(ctx.db)
        self.gaps: list[str] = []  # Used by the legacy verification section.

    @cached_property
    def until(self) -> str:
        return self.run.finished_at or self.now

    @cached_property
    def filing(self) -> list[repo.FilingFact]:
        return repo.filing_facts(self.ctx.db, self.since)

    @cached_property
    def outside(self) -> list[repo.OutsideFact]:
        return repo.outside_facts(self.ctx.db, self.since)

    @cached_property
    def unsynced(self) -> dict[str, list[str]]:
        return {
            source: sorted(folder.name for folder in folders)
            for source, folders in self.sync_failures.items()
        }

    def name(self, source: repo.SourceFact) -> str:
        plain = (source.label or source.id).translate({ord(c): " " for c in "|[]()*`_<>#"})
        return " ".join(plain.split())

    def failed_check(self, source: repo.SourceFact) -> str:
        record = self.checks.get(source.id)
        if record is None or record.result not in ("missing", "not_sent") or not record.result_at:
            return ""
        recent = parse(self.now) - parse(record.result_at) < delivery_check.FAILED_NOTE_FOR
        return " The delivery check also failed." if recent else ""

    def confirmed_by_check(self, source: repo.SourceFact) -> str:
        record = self.checks.get(source.id)
        if record is None or record.result != "arrived" or record.result_at != source.fresh_as_of:
            return ""
        return when(record.result_at, self.zone)


def _coverage(facts: Facts) -> list[str]:
    lines: list[str] = []
    for source in facts.sources:
        problems: list[str] = []
        gap = mail_gap(source)
        if source.health is None:
            problems.append("no check recorded")
        elif source.health != "ok":
            cause = HEALTH_TEXT.get(source.health, source.health)
            if facts.ctx.rehearsal and source.kind == "mail" and source.health == "stale":
                cause = "read from the Thunderbird cache"
            checked = when(source.checked_at, facts.zone)
            through = source.fresh_as_of or source.covered_through
            coverage = "no earlier confirmation recorded"
            if through:
                label = "last confirmed fresh" if source.fresh_as_of else "mail covered through"
                coverage = f"{label} {when(through, facts.zone)}"
            problems.append(f"{cause}, last checked {checked}, {coverage}")
        if gap and gap > timedelta():
            start, end = when(source.gap_from, facts.zone), when(source.gap_to, facts.zone)
            problems.append(f"mail from {start} to {end} is unread")
        elif source.kind == "mail" and source.health == "ok" and not source.covered_through:
            problems.append("mail coverage has not been recorded")
        folders = facts.sync_failures.get(source.id, [])
        if folders:
            since = min(f.catchup_from or f.synced_at or f.attempted_at for f in folders)
            names = ", ".join(_one_line(f.name, 48) for f in folders[:3])
            more = f" and {len(folders) - 3} more" if len(folders) > 3 else ""
            at = when(since, facts.zone)
            problems.append(f"mail may be missing since {at}: {names}{more} did not sync")
        if problems:
            label = _source_label(source)
            check = facts.failed_check(source)
            if check:
                problems.append(check.strip().removesuffix("."))
            lines.append(f"Explain first — {label}: {', '.join(problems)}.")
    return lines


def _source_label(source: repo.SourceFact) -> str:
    return _one_line(source.label or source.id, 80)


def _timing(facts: Facts) -> list[str]:
    run, zone = facts.run, facts.zone
    lines: list[str] = []
    if run.started_at and parse(run.started_at) - parse(run.due_at) > LATE_START:
        due, began = (
            parse(t).astimezone(zone).strftime("%H:%M") for t in (run.due_at, run.started_at)
        )
        lines.append(f"This pass started late — due {due}, started {began}.")
    update = report_update(facts.ctx.db, run.report_owner) if run.report_owner else None
    for missed in missed_runs_before(facts.ctx.db, run, update.updated_at if update else None):
        at = parse(missed.due_at).astimezone(zone).strftime("%H:%M")
        lines.append(f"Missed pass today — {missed.schedule}, due {at}.")
    return lines


def _actions(facts: Facts) -> list[str]:
    db = facts.ctx.db
    held = repo.held_drafts(db)
    rows = memory_repo.action_lines(
        db,
        "c.state = 'open' AND a.important = 0 "
        "AND (a.snooze_until IS NULL OR a.snooze_until <= ?) "
        "AND (a.for_owner = 1 OR a.due_at <= ?)",
        (facts.now, facts.now),
    )
    result: list[str] = []
    for row in rows:
        due = bool(row.due_at and row.due_at <= facts.now)
        label = "Draft awaiting approval" if row.handle in held else "Needs owner"
        if not row.for_owner:
            label = "Overdue action"
        note = ""
        if row.due_at:
            note = f" — {'overdue since' if due else 'due'} {when(row.due_at, facts.zone)}"
        result.append(f"{label} — {_one_line(row.card_title, 80)}: {_one_line(row.title)}{note}")
    return result


def _dates(facts: Facts) -> list[str]:
    result = [
        f"Important date — {_one_line(item.title)} at {when(item.start, facts.zone)}"
        " (acknowledgement due)."
        for item in appointments.dates(facts.ctx)
        if item.due
    ]
    for event in attention_repo.current_calendar_conflicts(facts.ctx.db):
        if event.attrs.until and event.attrs.until > facts.now:
            result.append(_one_line(event.summary))
    return result


def _changes(facts: Facts) -> list[str]:
    if facts.ctx.rehearsal:
        return _simulated_changes(facts)
    lines: list[str] = []
    filing: Counter[str] = Counter()
    for change in repo.change_facts(facts.ctx.db, facts.since, facts.until):
        if change.source in facts.ctx.sources.test_only:
            continue
        if change.kind in _FILING:
            if change.count:
                filing[_FILING[change.kind]] += change.count
            if change.failed or change.state != "confirmed":
                filing["unsuccessful or unconfirmed"] += change.failed or 1
            continue
        label = _CHANGES.get(change.kind, change.kind)
        outcome = "confirmed"
        if change.state in MAY_HAVE_HAPPENED_STATES:
            outcome = "outcome uncertain"
        elif change.state != "confirmed":
            outcome = "failed"
        lines.append(f"This pass — {label} {outcome}: {_one_line(change.detail or change.source)}.")
    if filing:
        lines.append(
            "This pass — filing: " + ", ".join(f"{n} {name}" for name, n in filing.items())
        )
    for item in repo.outside_facts(facts.ctx.db, facts.since, facts.until):
        state = OUTSIDE_STATE_WORDS.get(item.state, item.state)
        lines.append(f"This pass — {_one_line(item.what)} ({_one_line(item.where)}): {state}.")
    for source in facts.sources:
        record = facts.checks.get(source.id)
        if (
            record
            and record.result == "arrived"
            and record.result_at
            and facts.since <= record.result_at <= facts.until
        ):
            lines.append(
                f"This pass — delivery check for {_source_label(source)} arrived at "
                f"{when(record.result_at, facts.zone)}."
            )
    return lines


def _simulated_changes(facts: Facts) -> list[str]:
    lines: list[str] = []
    filing: Counter[str] = Counter()
    for item in list_intents(facts.ctx.db):
        if not facts.since <= item["at"] <= facts.until:
            continue
        if item["kind"] in _FILING:
            filing[_FILING[item["kind"]]] += item["count"]
        else:
            lines.append(f"Simulated this pass — {_one_line(item['summary'])}.")
    if filing:
        lines.append(
            "Simulated this pass — filing: "
            + ", ".join(f"{n} {name}" for name, n in filing.items())
        )
    return lines


@dataclass(frozen=True)
class ReportFact:
    text: str
    finding: int | None = None


def report_facts(ctx: Context, run: RunRow) -> list[ReportFact]:
    """One line per applicable fact, with recorded coverage problems first."""
    facts = Facts(ctx, run, zone_of(ctx, run))
    concerns = [
        ReportFact(f"Review concern (include if material) — {text}", finding=ident)
        for ident, text in review_findings.pending_concerns(ctx)
    ]
    return [
        *(ReportFact(text) for text in [*_coverage(facts), *_timing(facts)]),
        *concerns,
        *(ReportFact(text) for text in [*_actions(facts), *_dates(facts), *_changes(facts)]),
    ]
