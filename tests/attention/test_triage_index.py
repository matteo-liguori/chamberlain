"""T-7a: the first triage pull is compact across the daily mailboxes."""

from dataclasses import replace
from typing import Any

import pytest

from chamberlain.app.context import Context, SourceRouter
from chamberlain.app.core import App
from chamberlain.attention import repo
from chamberlain.attention.handlers import HANDLERS, HOOKS
from chamberlain.attention.models import draft
from chamberlain.connectors.fake import FakeProvider
from chamberlain.domain.events import EventKind
from chamberlain.domain.mail import Folder, FolderRole
from chamberlain.schema.errors import ChamberlainError, ErrorCode


@pytest.mark.parametrize("listing_unavailable", [False, True])
def test_next_adds_index_after_a_quiet_start_and_lists_only_daily_filing_folders(
    ctx: Context,
    fake: FakeProvider,
    seed: Any,
    monkeypatch: pytest.MonkeyPatch,
    listing_unavailable: bool,
) -> None:
    daily, test_only = "mail:daily", "mail:sandbox"
    for source in (daily, test_only):
        fake.mail.add_source(source)
        seed.source(source)
    sources = SourceRouter(
        mail=dict.fromkeys((daily, "mail:test", test_only), fake.mail),
        test_only=frozenset({test_only}),
    )
    seed.card("Open project")
    for source in (daily, "mail:test"):
        fake.mail.add_folder(source, "clients", "Clients")
        fake.mail.add_folder(source, "system", "Templates")
        fake.mail.add_folder(source, "junk", "Junk", FolderRole.JUNK)
    list_folders = fake.mail.folders

    def folders(source: str) -> list[Folder]:
        if listing_unavailable and source == daily:
            raise ChamberlainError(ErrorCode.SOURCE_UNAVAILABLE, "Simulated listing failure.")
        return [
            folder.model_copy(update={"system": True}) if folder.id == "system" else folder
            for folder in list_folders(source)
        ]

    monkeypatch.setattr(fake.mail, "folders", folders)
    app = App(replace(ctx, sources=sources), HANDLERS, HOOKS)
    started = app.call("start", {}).model_dump(mode="json", exclude_none=True)["data"]
    assert "open_cards" not in started
    assert "folders" not in started
    for index, source in enumerate((daily, "mail:test")):
        repo.insert_event(
            ctx.db,
            f"evt_triage{index:08}",
            draft(EventKind.MAIL_NEW_UNMATCHED, source, "One new message."),
            seed.ts(),
        )

    request = {"session": started["session"], "limit": 1}
    first = app.call("next", request).model_dump(mode="json", exclude_none=True)
    assert first["ok"], first.get("error")
    assert first["data"]["work"][0]["kind"] == "mail.new_unmatched"
    assert first["coverage"]["complete"] is (not listing_unavailable)
    if listing_unavailable:
        assert first["coverage"]["gaps"] == [
            {"source": daily, "reason": "Could not list filing folders."}
        ]
    assert [card["title"] for card in first["data"]["open_cards"]] == ["Open project"]
    assert {
        (folder["source"], folder["id"], folder["content"]["text"])
        for folder in first["data"]["folders"]
    } == {
        (source, folder, name)
        for source in (("mail:test",) if listing_unavailable else (daily, "mail:test"))
        for folder, name in (("clients", "Clients"), ("f-archive", "Archive"))
    }
    second = app.call("next", request).model_dump(mode="json", exclude_none=True)
    assert second["ok"]
    assert len(second["data"]["work"]) == 1
    assert "open_cards" not in second["data"]
    assert "folders" not in second["data"]
