"""Lasting facts."""

import sqlite3
from datetime import timedelta
from typing import Any

import pytest
from memory_helpers import SESSION

from chamberlain.app.core import App
from chamberlain.limits import FACT_SUBJECTS_LINE_MAX, FACT_VALUE_MAX, FACTS_MAX
from chamberlain.memory import facts
from chamberlain.ports.clock import ManualClock
from chamberlain.schema.errors import ErrorCode

pytestmark = pytest.mark.usefixtures("session")


def keep(app: App, subject: str, field: str, text: str) -> Any:
    return app.call(
        "keep",
        {"session": SESSION, "kind": "fact", "subject": subject, "field": field, "text": text},
    )


def find(app: App, query: str | None = None) -> list[str]:
    request: dict[str, Any] = {"session": SESSION, "scope": "facts"}
    if query is not None:
        request["query"] = query
    reply = app.call("find", request)
    assert reply.ok, reply.error
    return [f"{h.handle} | {h.content.text}" for h in reply.data.hits if h.content]  # type: ignore[union-attr]


def rows(db: sqlite3.Connection) -> list[tuple[str, str]]:
    return [(r["field"], r["value"]) for r in db.execute("SELECT * FROM facts")]


def test_keeping_the_same_subject_and_field_twice_replaces_the_value(
    app: App, db: sqlite3.Connection
) -> None:
    first = keep(app, "Ada Example", "email", "ada@example.org")
    second = keep(app, "ada example", "EMAIL", "ada@example.net")  # case differs: same fact

    assert (first.data.change, second.data.change) == ("added", "replaced")
    assert first.data.handle == second.data.handle
    assert rows(db) == [("EMAIL", "ada@example.net")]
    assert db.execute("SELECT updated_by FROM facts").fetchone()[0] == SESSION


def test_the_row_cap_and_the_value_length_are_refused_with_a_fix(
    app: App, db: sqlite3.Connection, clock: ManualClock
) -> None:
    for number in range(FACTS_MAX):
        facts.put(db, clock, subject=f"Person {number}", field="note", value="x", by="owner")

    full = keep(app, "One more", "note", "x")
    assert full.error is not None
    assert full.error.code is ErrorCode.REQUEST_TOO_LARGE
    assert "Forget an old fact" in full.error.fix
    assert keep(app, "Person 7", "note", "changed").ok  # replacing needs no room

    long = keep(app, "Person 0", "note", "y" * (FACT_VALUE_MAX + 1))
    assert long.error is not None
    assert long.error.code is ErrorCode.REQUEST_TOO_LARGE
    assert (db.execute("SELECT value FROM facts WHERE subject = 'Person 0'").fetchone()[0]) == "x"


def test_find_facts_matches_subject_field_or_value_and_forget_deletes(
    app: App, db: sqlite3.Connection
) -> None:
    handle = keep(app, "Ada Example", "pronouns", "she/her").data.handle
    keep(app, "mail:shared", "use for", "household bills")
    keep(app, "Bo Sample", "email", "bo@example.org")

    assert find(app, "ADA") == [f"{handle} | Ada Example | pronouns: she/her"]
    assert len(find(app, "email")) == 1
    assert len(find(app, "household")) == 1
    assert len(find(app)) == 3

    forgotten = app.call("forget", {"session": SESSION, "handle": handle})
    assert forgotten.ok, forgotten.error
    assert find(app, "ada") == []
    assert app.call("forget", {"session": SESSION, "handle": handle}).error is not None


def test_the_start_line_is_bounded_newest_first_and_absent_when_empty(
    db: sqlite3.Connection, clock: ManualClock
) -> None:
    assert facts.start_line(db) is None

    facts.put(db, clock, subject="Older", field="a", value="x", by="owner")
    clock.advance(minutes=1)
    facts.put(db, clock, subject="Newer", field="a", value="x", by="owner")
    facts.put(db, clock, subject="Newer", field="b", value="x", by="owner")
    newest = facts.start_line(db)
    assert newest is not None
    assert newest.text == "3 facts on file, about: Newer, Older"

    for number in range(60):
        clock.advance(minutes=1)
        facts.put(
            db, clock, subject=f"Somebody Long-Named {number:03}", field="a", value="x", by="owner"
        )
    found = facts.start_line(db)
    assert found is not None
    line = found.text
    assert len(line) <= FACT_SUBJECTS_LINE_MAX
    assert line.endswith("…")
    assert line.startswith("63 facts on file, about: Somebody Long-Named 059")


def test_find_facts_keeps_to_the_dates_asked_for(app: App, clock: ManualClock) -> None:
    keep(app, "Ada Example", "email", "ada@example.org")
    clock.advance(hours=72)
    handle = keep(app, "Bo Sample", "email", "bo@example.org").data.handle
    since = (clock.now() - timedelta(days=1)).isoformat()

    reply = app.call("find", {"session": SESSION, "scope": "facts", "since": since})
    assert reply.ok, reply.error
    assert [hit.handle for hit in reply.data.hits] == [handle]  # type: ignore[union-attr]
