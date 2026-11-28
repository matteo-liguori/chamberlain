"""Read back and modify simulated provider results through the ordinary tools."""

from collections.abc import Callable
from contextlib import closing
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest

from chamberlain.app.context import SourceRouter
from chamberlain.app.core import App
from chamberlain.app.wiring import build_app
from chamberlain.connections import rehearsal
from chamberlain.connectors.fake import FakeProvider
from chamberlain.dataroot import rehearsal_info
from chamberlain.domain.calendar import (
    CalendarEvent,
    CalendarQuery,
    EventFields,
    Frequency,
    Recurrence,
)
from chamberlain.domain.mail import MailQuery
from chamberlain.ports.clock import ManualClock
from chamberlain.ports.page import Page
from chamberlain.writes.confirm import confirm_grant

MAIL = "mail:projection"
CALENDAR = "calendar:projection"


@pytest.fixture
def provider(clock: ManualClock, monkeypatch: pytest.MonkeyPatch) -> FakeProvider:
    fake = FakeProvider(clock)
    fake.mail.add_source(MAIL)
    fake.calendar.add_source(CALENDAR)

    def forbidden(*args: object, **kwargs: object) -> None:
        pytest.fail("A simulated write reached the provider.")

    for port in (fake.mail, fake.calendar):
        monkeypatch.setattr(port, "dispatch", forbidden)
        monkeypatch.setattr(port, "reconcile", forbidden)
    monkeypatch.setattr(fake.mail, "sync_folders", forbidden)
    return fake


@pytest.fixture
def open_copy(
    data_root: Path, clock: ManualClock, monkeypatch: pytest.MonkeyPatch, provider: FakeProvider
) -> Callable[[], App]:
    monkeypatch.setattr(rehearsal, "schedule_expiry", lambda *_: None)
    with closing(build_app(data_root, clock=clock)):
        pass
    copy = rehearsal.start(data_root, clock=clock)
    marker = rehearsal_info(copy, clock=clock)
    assert marker is not None
    sources = SourceRouter(mail={MAIL: provider.mail}, calendar={CALENDAR: provider.calendar})

    def open_app() -> App:
        return build_app(copy, clock=clock, sources=sources, rehearsal=marker)

    return open_app


def call(app: App, tool: str, **params: Any) -> dict[str, Any]:
    reply = app.call(tool, params).model_dump(mode="json", exclude_none=True)
    assert reply["ok"], reply.get("error")
    return reply["data"]


def simulate(app: App, session: str, **intent: Any) -> dict[str, Any]:
    proposed = call(app, "propose", session=session, intent=intent)
    if not proposed["ready"]:
        confirm_grant(
            app.context, proposed["grant"], {"content_sha256": proposed["content_sha256"]}
        )
    operation = call(app, "do", session=session, operation=proposed["operation"])["operation"]
    assert operation["state"] == "confirmed"
    return operation


def test_created_calendar_event_can_be_read_changed_and_deleted(
    open_copy: Callable[[], App], clock: ManualClock
) -> None:
    starts = clock.now() + timedelta(days=3)
    ends = starts + timedelta(hours=1)
    original = {
        "title": "Rehearsal equipment check",
        "start": starts.isoformat(),
        "end": ends.isoformat(),
    }
    window = {
        "scope": "calendar",
        "source": CALENDAR,
        "since": (starts - timedelta(hours=1)).isoformat(),
        "until": (ends + timedelta(hours=1)).isoformat(),
    }
    with closing(open_copy()) as app:
        session = call(app, "start", agent="calendar-proof")["session"]
        assert call(app, "find", session=session, **window)["hits"] == []
        event = simulate(app, session, kind="calendar.create", source=CALENDAR, event=original)[
            "result_ref"
        ]

    with closing(open_copy()) as app:
        session = call(app, "start", agent="calendar-proof")["session"]
        [hit] = call(app, "find", session=session, **window)["hits"]
        assert hit["handle"] == event
        before = call(app, "open", session=session, handle=event, part="body")
        assert original["title"] in before["content"]["text"]
        changed = dict(original, title="Revised rehearsal equipment check")
        simulate(
            app,
            session,
            kind="calendar.update",
            source=CALENDAR,
            event_ref=event,
            expected_etag=before["view"]["etag"],
            event=changed,
        )
        after = call(app, "open", session=session, handle=event, part="body")
        assert changed["title"] in after["content"]["text"]
        assert after["view"]["etag"] != before["view"]["etag"]
        simulate(
            app,
            session,
            kind="calendar.delete",
            source=CALENDAR,
            event_ref=event,
            expected_etag=after["view"]["etag"],
        )
        assert call(app, "find", session=session, **window)["hits"] == []
        cancelled = call(app, "open", session=session, handle=event)
        assert cancelled["view"]["status"] == "cancelled"


def test_saved_draft_can_be_read_edited_and_discarded(open_copy: Callable[[], App]) -> None:
    new = {"subject": "Rehearsal draft", "body": "Initial draft text."}
    drafts = {"scope": "mail", "source": MAIL, "folder": "drafts"}
    with closing(open_copy()) as app:
        session = call(app, "start", agent="draft-proof")["session"]
        assert call(app, "find", session=session, **drafts)["hits"] == []
        draft = simulate(app, session, kind="mail.draft_save", source=MAIL, **new)["result_ref"]

    with closing(open_copy()) as app:
        session = call(app, "start", agent="draft-proof")["session"]
        [hit] = call(app, "find", session=session, **drafts)["hits"]
        assert hit["handle"] == draft
        before = call(app, "open", session=session, handle=draft, part="body")
        assert before["content"]["text"] == new["body"]
        assert before["view"]["folder_role"] == "drafts"
        revised = {"subject": "Revised rehearsal draft", "body": "Edited draft text."}
        simulate(
            app,
            session,
            kind="mail.draft_update",
            source=MAIL,
            draft=draft,
            expected_sha256=before["view"]["raw_sha256"],
            **revised,
        )
        after = call(app, "open", session=session, handle=draft, part="body")
        assert after["content"]["text"] == revised["body"]
        assert after["view"]["raw_sha256"] != before["view"]["raw_sha256"]
        simulate(
            app,
            session,
            kind="mail.draft_discard",
            source=MAIL,
            draft=draft,
            expected_sha256=after["view"]["raw_sha256"],
        )
        assert call(app, "find", session=session, **drafts)["hits"] == []
        assert not app.call("open", {"session": session, "handle": draft}).ok


def test_cached_mail_reflects_simulated_read_and_filing_without_altering_the_provider(
    open_copy: Callable[[], App], provider: FakeProvider
) -> None:
    locator = provider.mail.add_message(
        MAIL, internet_message_id="<cache@example.org>", subject="Cached receipt"
    )
    search = {"scope": "mail", "source": MAIL}
    with closing(open_copy()) as app:
        session = call(app, "start", agent="filing-proof")["session"]
        [hit] = call(app, "find", session=session, folder="inbox", unread=True, **search)["hits"]
        message = hit["handle"]
        simulate(app, session, kind="mail.mark_read", source=MAIL, messages=[message])
        assert (
            call(app, "find", session=session, folder="inbox", unread=True, **search)["hits"] == []
        )
        assert call(app, "open", session=session, handle=message)["view"]["unread"] is False
        simulate(
            app, session, kind="mail.move", source=MAIL, messages=[message], to_folder="f-archive"
        )

    with closing(open_copy()) as app:
        session = call(app, "start", agent="filing-proof")["session"]
        assert call(app, "find", session=session, folder="inbox", **search)["hits"] == []
        [archived] = call(app, "find", session=session, folder="archive", **search)["hits"]
        assert archived["handle"] == message
        simulate(app, session, kind="mail.trash", source=MAIL, messages=[message])
        assert call(app, "find", session=session, folder="archive", **search)["hits"] == []
        [trashed] = call(app, "find", session=session, folder="trash", **search)["hits"]
        assert trashed["handle"] == message
        assert call(app, "open", session=session, handle=message)["view"]["folder_role"] == "trash"

    cached = provider.mail.read(MAIL, locator)
    assert cached.folder_id == "f-inbox"
    assert cached.unread


def test_simulated_send_is_visible_in_sent_without_faking_delivery(
    open_copy: Callable[[], App], provider: FakeProvider
) -> None:
    subject = "Rehearsal self-send"
    with closing(open_copy()) as app:
        session = call(app, "start", agent="sent-proof")["session"]
        operation = simulate(
            app,
            session,
            kind="mail.send",
            source=MAIL,
            to=["owner@example.org"],
            subject=subject,
            body="The simulated outgoing text.",
        )
        assert operation["verification"] == {"client_verified": True, "server_verified": False}

    with closing(open_copy()) as app:
        session = call(app, "start", agent="sent-proof")["session"]
        search = {"scope": "mail", "source": MAIL, "query": subject}
        [sent] = call(app, "find", session=session, folder="sent", **search)["hits"]
        opened = call(app, "open", session=session, handle=sent["handle"], part="body")
        assert opened["content"]["text"] == "The simulated outgoing text."
        assert call(app, "find", session=session, folder="inbox", **search)["hits"] == []

    assert provider.mail.search(MAIL, MailQuery(text=subject)).items == ()


@pytest.mark.parametrize("native_locator", [False, True])
def test_existing_opaque_series_keeps_known_occurrences_and_marks_timing_gaps(
    open_copy: Callable[[], App],
    provider: FakeProvider,
    clock: ManualClock,
    monkeypatch: pytest.MonkeyPatch,
    native_locator: bool,
) -> None:
    start = clock.now() + timedelta(days=3)
    fields = EventFields(
        title="Original recurring visit",
        start=start,
        end=start + timedelta(hours=1),
        recurrence=Recurrence(frequency=Frequency.DAILY, count=2),
    )
    series = provider.calendar.add_event(CALENDAR, fields)
    raw_read = provider.calendar.read
    raw_events = provider.calendar.events

    def provider_locator(event: CalendarEvent) -> CalendarEvent:
        if native_locator and event.is_occurrence:
            return event.model_copy(update={"locator": event.locator.replace("#", "/instance/")})
        return event

    def opaque(source: str, locator: str) -> CalendarEvent:
        event = provider_locator(raw_read(source, locator.replace("/instance/", "#")))
        return (
            event.model_copy(
                update={"fields": event.fields.model_copy(update={"recurrence": None})}
            )
            if event.is_series
            else event
        )

    monkeypatch.setattr(provider.calendar, "read", opaque)

    def events(source: str, query: CalendarQuery, cursor: str | None = None) -> Page[CalendarEvent]:
        page = raw_events(source, query, cursor)
        return page.model_copy(
            update={"items": tuple(provider_locator(item) for item in page.items)}
        )

    monkeypatch.setattr(provider.calendar, "events", events)
    window = {
        "scope": "calendar",
        "source": CALENDAR,
        "since": start.isoformat(),
        "until": (start + timedelta(days=2)).isoformat(),
    }
    revised = {"title": "Revised recurring visit", "start": fields.start, "end": fields.end}
    with closing(open_copy()) as app:
        session = call(app, "start", agent="opaque-calendar-proof")["session"]
        hits = call(app, "find", session=session, **window)["hits"]
        assert len(hits) == 2
        occurrence = hits[0]["handle"]
        view = call(app, "open", session=session, handle=occurrence)["view"]
        master = view["series"]
        master_view = call(app, "open", session=session, handle=master)["view"]
        simulate(
            app,
            session,
            kind="calendar.update",
            source=CALENDAR,
            event_ref=master,
            expected_etag=master_view["etag"],
            scope="series",
            event=revised,
        )

        reply = app.call("find", {"session": session, **window, "query": revised["title"]})
        assert reply.ok
        assert reply.coverage is not None
        assert reply.coverage.complete
        projected = reply.model_dump(mode="json")["data"]["hits"]
        assert [hit["handle"] for hit in projected] == [hit["handle"] for hit in hits]
        assert [hit["when"] for hit in projected] == [hit["when"] for hit in hits]
        event = call(app, "open", session=session, handle=occurrence, part="body")
        assert revised["title"] in event["content"]["text"]
        visit = dict(revised, title="Follow-up for one date")
        simulate(
            app,
            session,
            kind="calendar.update",
            source=CALENDAR,
            event_ref=occurrence,
            expected_etag=event["view"]["etag"],
            scope="occurrence",
            event=visit,
        )
        event = call(app, "open", session=session, handle=occurrence, part="body")
        assert visit["title"] in event["content"]["text"]

        master_view = call(app, "open", session=session, handle=master)["view"]
        simulate(
            app,
            session,
            kind="calendar.update",
            source=CALENDAR,
            event_ref=master,
            expected_etag=master_view["etag"],
            scope="series",
            event=dict(
                revised,
                start=fields.start + timedelta(hours=1),
                end=fields.end + timedelta(hours=1),
            ),
        )
        uncertain = app.call("find", {"session": session, **window})
        assert uncertain.ok
        assert uncertain.coverage is not None
        assert not uncertain.coverage.complete
        assert [gap.source for gap in uncertain.coverage.gaps] == [CALENDAR]
        assert [hit["handle"] for hit in uncertain.model_dump(mode="json")["data"]["hits"]] == [
            hit["handle"] for hit in hits
        ]
        assert raw_read(CALENDAR, series).fields == fields
