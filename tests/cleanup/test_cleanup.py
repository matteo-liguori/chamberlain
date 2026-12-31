"""The owner's clean-up rules: old mail to Trash. Trash reaches no one, so no permission (D1)."""

from collections.abc import Iterator
from contextlib import closing, contextmanager
from dataclasses import replace
from datetime import timedelta
from pathlib import Path

from chamberlain.app.core import App
from chamberlain.attention.handlers import HOOKS
from chamberlain.cleanup.rules import CleanupConfig, CleanupRule, own_folders
from chamberlain.cleanup.run import CleanupReport, daily_cleanup, run_cleanup
from chamberlain.domain.mail import Folder, FolderRole, MailQuery
from chamberlain.wiring.app import app_handlers, tick_steps
from chamberlain_dev.livetest.fakeworld import FAKE_MAIL_A, FakeLab, build_fake_lab

RULES = CleanupConfig(
    rules=(
        CleanupRule(
            name="Inbox-only mail after three years",
            sources=(FAKE_MAIL_A,),
            folder="inbox",
            older_than_days=1095,
            only_unfiled=True,
        ),
    )
)


def add_old_mail(lab: FakeLab, message_id: str) -> None:
    lab.provider.mail.add_message(
        FAKE_MAIL_A, internet_message_id=message_id, date=lab.clock.now() - timedelta(days=4 * 365)
    )


@contextmanager
def lab_with_old_mail(tmp_path: Path) -> Iterator[FakeLab]:
    """The fake lab with one four-year-old message in its inbox."""
    with closing(build_fake_lab(tmp_path / "data")) as lab:
        add_old_mail(lab, "<old@x>")
        yield lab


def inbox_ids(lab, folder: str = "f-inbox") -> set[str]:  # type: ignore[no-untyped-def]
    page = lab.provider.mail.search(FAKE_MAIL_A, MailQuery(folder_id=folder, limit=50))
    return {item.internet_message_id for item in page.items}


def test_old_inbox_mail_goes_to_trash_in_one_write_and_asks_for_no_permission(
    tmp_path: Path,
) -> None:
    lab = build_fake_lab(tmp_path / "data")
    try:
        sessions_before = lab.app.context.db.execute("SELECT COUNT(*) FROM sessions").fetchone()[0]
        now = lab.clock.now()
        for number in (1, 2):
            lab.provider.mail.add_message(
                FAKE_MAIL_A,
                internet_message_id=f"<old{number}@x>",
                date=now - timedelta(days=4 * 365),
            )
        lab.provider.mail.add_message(
            FAKE_MAIL_A, internet_message_id="<recent@x>", date=now - timedelta(days=30)
        )
        # Also filed in one of the owner's own folders: kept (Gmail Trash strips labels).
        lab.provider.mail.add_folder(FAKE_MAIL_A, "f-bank", "Bank")
        for folder in ("f-inbox", "f-bank"):
            lab.provider.mail.add_message(
                FAKE_MAIL_A,
                folder_id=folder,
                internet_message_id="<filed@x>",
                date=now - timedelta(days=4 * 365),
            )
        plan = run_cleanup(lab.app.context, RULES, dry_run=True)
        assert plan.planned == {"Inbox-only mail after three years": 2}
        assert inbox_ids(lab) == {"<old1@x>", "<old2@x>", "<recent@x>", "<filed@x>"}, (
            "a plan moves nothing"
        )

        db = lab.app.context.db
        writes_before = db.execute("SELECT COUNT(*) FROM operations").fetchone()[0]
        done = run_cleanup(lab.app.context, RULES, dry_run=False)
        assert db.execute("SELECT COUNT(*) FROM sessions").fetchone()[0] == sessions_before
        assert (
            db.execute(
                "SELECT COUNT(*) FROM audit_log WHERE actor='system:cleanup' "
                "AND kind='operation.dispatched'"
            ).fetchone()[0]
            == 1
        )
        assert (done.moved, done.failed) == (2, [])
        writes = db.execute("SELECT COUNT(*) FROM operations").fetchone()[0]
        assert writes - writes_before == 1, "one write moves the whole batch"
        assert db.execute("SELECT COUNT(*) FROM grants").fetchone()[0] == 0
        assert inbox_ids(lab) == {"<recent@x>", "<filed@x>"}
        assert inbox_ids(lab, "f-trash") == {"<old1@x>", "<old2@x>"}
        assert run_cleanup(lab.app.context, RULES, dry_run=True).planned == {
            "Inbox-only mail after three years": 0
        }
    finally:
        lab.close()


def test_a_keep_folder_longer_than_one_page_is_read_to_its_end(tmp_path: Path) -> None:
    with lab_with_old_mail(tmp_path) as lab:
        old = lab.clock.now() - timedelta(days=4 * 365)
        lab.provider.mail.add_folder(FAKE_MAIL_A, "f-bank", "Bank")
        for number in range(201):
            lab.provider.mail.add_message(
                FAKE_MAIL_A,
                folder_id="f-bank",
                internet_message_id=f"<bank{number}@x>",
                date=old - timedelta(days=number),
            )
        add_old_mail(lab, "<bank200@x>")  # the oldest, so on the second page
        report = run_cleanup(lab.app.context, RULES, dry_run=False)
        assert (report.moved, report.failed) == (1, [])
        assert "<bank200@x>" in inbox_ids(lab)
        assert "<old@x>" not in inbox_ids(lab)


def test_the_background_clean_up_is_off_by_default_and_runs_once_a_day(tmp_path: Path) -> None:
    with lab_with_old_mail(tmp_path) as lab:
        assert CleanupConfig().enabled is False
        assert daily_cleanup(lab.app.context, RULES) is None, "not turned on: nothing at all"
        assert lab.app.context.db.execute("SELECT COUNT(*) FROM grants").fetchone()[0] == 0

        on = RULES.model_copy(update={"enabled": True})
        first = daily_cleanup(lab.app.context, on)
        assert first is not None
        assert first.moved == 1
        assert inbox_ids(lab) == set()
        add_old_mail(lab, "<old2@x>")
        assert daily_cleanup(lab.app.context, on) is None, "at most once a day"
        lab.clock.advance(hours=24)
        second = daily_cleanup(lab.app.context, on)
        assert second is not None
        assert second.moved == 1


def test_an_agents_start_runs_the_clean_up_and_reports_it(tmp_path: Path) -> None:
    with lab_with_old_mail(tmp_path) as lab:
        on = RULES.model_copy(update={"enabled": True})
        steps = tick_steps(cleanup=on)
        app = App(replace(lab.app.context, tick_steps=steps), app_handlers(), HOOKS)

        second = app.call("start", {"agent": "codex"})
        assert second.data is not None
        assert second.data.model_dump(mode="json")["housekeeping"] == [
            "Clean-up moved 1 emails to Trash: "
            f"Inbox-only mail after three years ({FAKE_MAIL_A}) 1."
        ]
        assert inbox_ids(lab) == set()
        third = app.call("start", {"agent": "codex"})
        assert third.data is not None
        assert third.data.model_dump(mode="json")["housekeeping"] == [], (
            "once a day; silent when idle"
        )


def test_no_limit_but_a_big_run_asks_the_agent_to_glance_at_trash() -> None:
    report = CleanupReport(
        moved_by={("Old", "mail:kcl"): 101, ("Old", "mail:personal"): 100},
    )
    assert report.summary() == [
        "Clean-up moved 201 emails to Trash: Old (mail:kcl) 101; Old (mail:personal) 100.",
        "That is more than 100 from mail:kcl: glance at Trash there to check nothing the "
        "owner wants went with it.",
    ]


def test_a_message_in_one_of_the_owners_folders_or_starred_is_kept() -> None:
    folders = [
        Folder(id="inbox", name="Inbox", path="/INBOX", role=FolderRole.INBOX),
        Folder(id="all", name="All Mail", path="/[Gmail]/All Mail", role=FolderRole.ARCHIVE),
        Folder(id="star", name="Starred", path="/[Gmail]/Starred", role=FolderRole.OTHER),
        Folder(id="imp", name="Important", path="/[Gmail]/Important", role=FolderRole.OTHER),
        Folder(id="bank", name="Bank", path="/Bank", role=FolderRole.OTHER),
        Folder(id="trash", name="Trash", path="/[Gmail]/Trash", role=FolderRole.TRASH),
    ]
    assert own_folders(folders) == {"bank", "star"}
