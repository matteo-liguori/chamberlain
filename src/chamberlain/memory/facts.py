"""Lasting facts: who people are, which mailbox is for what, which calendars to report.

One row per subject and
field, case-insensitively; setting it again replaces the value. A fact never closes and the
sweeper deletes nothing: it stays until the agent or the owner forgets it. The agent reads facts
with `find` (scope `facts`) and learns at `start` how many there are and about whom.
"""

import sqlite3

from chamberlain.app.context import Context, Result
from chamberlain.domain.handles import HandleKind, new_handle
from chamberlain.domain.timefmt import parse, ts
from chamberlain.limits import (
    FACT_FIELD_MAX,
    FACT_SUBJECT_MAX,
    FACT_SUBJECTS_LINE_MAX,
    FACT_VALUE_MAX,
    FACTS_MAX,
)
from chamberlain.memory import repo
from chamberlain.memory.retrieval import Snapshot, in_window
from chamberlain.ports.clock import Clock
from chamberlain.schema.envelope import ContentKind, ContentLine
from chamberlain.schema.errors import ChamberlainError, ErrorCode
from chamberlain.schema.tools import FindRequest, ForgetResponse, Hit, KeepKind, KeepResponse
from chamberlain.store.db import transaction

OWNER = "owner"
"""`updated_by` of a fact the owner set from the command line."""


def _clean(name: str, text: str | None, limit: int) -> str:
    flat = " ".join((text or "").split())
    if not flat or len(flat) > limit:
        raise ChamberlainError(
            ErrorCode.REQUEST_TOO_LARGE if flat else ErrorCode.REQUEST_INVALID,
            f"A fact's {name} is 1 to {limit} characters.",
            fix=f"Give {name} in at most {limit} characters.",
            field="text" if name == "value" else name,
        )
    return flat


def put(
    db: sqlite3.Connection,
    clock: Clock,
    *,
    subject: str | None,
    field: str | None,
    value: str | None,
    by: str,
) -> tuple[str, bool]:
    """Add the fact or replace its value. Returns its handle and whether it was replaced."""
    subject = _clean("subject", subject, FACT_SUBJECT_MAX)
    field = _clean("field", field, FACT_FIELD_MAX)
    value = _clean("value", value, FACT_VALUE_MAX)
    now = ts(clock.now())
    with transaction(db):
        row = repo.fact_by_key(db, subject, field)
        if row is not None:
            handle = str(row["handle"])
            repo.update_fact(
                db, handle=handle, subject=subject, field=field, value=value, now=now, by=by
            )
            return handle, True
        if repo.count_facts(db) >= FACTS_MAX:
            raise ChamberlainError(
                ErrorCode.REQUEST_TOO_LARGE,
                f"{FACTS_MAX} facts are on file.",
                fix="Forget an old fact you no longer need, then keep this one.",
            )
        handle = new_handle(HandleKind.FACT)
        repo.insert_fact(
            db, handle=handle, subject=subject, field=field, value=value, now=now, by=by
        )
        return handle, False


def remove(db: sqlite3.Connection, handle: str) -> None:
    with transaction(db):
        if repo.delete_fact(db, handle) == 0:
            raise ChamberlainError(ErrorCode.REQUEST_UNKNOWN_HANDLE, "No such fact.")


def line(row: sqlite3.Row) -> str:
    return f"{row['subject']} | {row['field']}: {row['value']}"


def search(db: sqlite3.Connection, query: str | None) -> list[sqlite3.Row]:
    """Facts whose subject, field or value contains `query`, ignoring case; all without one."""
    needle = (query or "").casefold()
    return [
        row
        for row in repo.all_facts(db)
        if not needle or needle in f"{row['subject']}\n{row['field']}\n{row['value']}".casefold()
    ]


def keep_fact(ctx: Context, subject: str | None, field: str | None, text: str | None) -> Result:
    handle, replaced = put(
        ctx.db,
        ctx.clock,
        subject=subject,
        field=field,
        value=text,
        by=ctx.session or OWNER,
    )
    return Result(
        KeepResponse(handle=handle, kind=KeepKind.FACT, change="replaced" if replaced else "added")
    )


def forget_fact(ctx: Context, handle: str) -> Result:
    remove(ctx.db, handle)
    return Result(ForgetResponse(handle=handle, released=True, deleted=True))


def find_facts(ctx: Context, request: FindRequest) -> Snapshot:
    """One hit per fact, `subject | field: value`, so no `open` is needed to read it.
    `since` and `until` go by when a fact was last set."""
    return Snapshot(
        hits=tuple(
            Hit(
                handle=str(row["handle"]),
                kind="fact",
                when=parse(str(row["updated_at"])),
                content=ContentLine(
                    origin=str(row["handle"]),
                    kind=ContentKind.STORED_TEXT,
                    text=line(row),
                ),
            )
            for row in search(ctx.db, request.query)
            if in_window(request, str(row["updated_at"]))
        )
    )


def start_line(db: sqlite3.Connection) -> ContentLine | None:
    """How many facts are on file and about whom, for `start`; None when there are none.

    The subjects are stored text, so the line is `Content` (E-7), owned by the newest fact."""
    count = repo.count_facts(db)
    if count == 0:
        return None
    subjects = repo.fact_subjects(db)
    seen: dict[str, str] = {}
    for _, subject in subjects:
        seen.setdefault(subject.casefold(), subject)
    text = f"{count} {'fact' if count == 1 else 'facts'} on file, about: " + ", ".join(
        seen.values()
    )
    if len(text) > FACT_SUBJECTS_LINE_MAX:
        text = text[: FACT_SUBJECTS_LINE_MAX - 1].rstrip(", ") + "…"
    return ContentLine(origin=subjects[0][0], kind=ContentKind.STORED_TEXT, text=text)
