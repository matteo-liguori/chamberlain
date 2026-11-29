"""Only a normal tick for daily Thunderbird sources starts the tray app."""

from pathlib import Path

from chamberlain.connections.desktop import ensure_thunderbird


class Desktop:
    started = 0

    def running(self) -> bool:
        return self.started > 0

    def close(self) -> None:
        raise AssertionError("scheduled tick must never close Thunderbird")

    def start(self) -> None:
        self.started += 1


def test_tick_starts_thunderbird_only_for_daily_sources(tmp_path: Path) -> None:
    root = tmp_path / "private"
    cfg = root / "config" / "connections.yaml"
    cfg.parent.mkdir(parents=True)
    daily = b"""sources:
  mail:daily:
    kind: thunderbird
    mailbox: owner@example.org
    account_id: synthetic
    inbox_folder_id: inbox
    sent_folder_id: sent
    draft_folder_id: drafts
    trash_folder_id: trash
"""
    desktop = Desktop()
    cfg.write_bytes(daily + b"    test_only: true\n")
    ensure_thunderbird(root, rehearsal=False, desktop=desktop)
    assert desktop.started == 0
    cfg.write_bytes(daily)
    ensure_thunderbird(root, rehearsal=True, desktop=desktop)
    assert desktop.started == 0
    ensure_thunderbird(root, rehearsal=False, desktop=desktop)
    ensure_thunderbird(root, rehearsal=False, desktop=desktop)
    assert desktop.started == 1


def test_tick_leaves_thunderbird_closed_after_a_deliberate_close(tmp_path: Path) -> None:
    from datetime import UTC, datetime, timedelta

    from chamberlain.connectors.thunderbird.update import mark_closed

    root = tmp_path / "private"
    cfg = root / "config" / "connections.yaml"
    cfg.parent.mkdir(parents=True)
    cfg.write_bytes(
        b"""sources:
  mail:daily:
    kind: thunderbird
    mailbox: owner@example.org
    account_id: synthetic
    inbox_folder_id: inbox
    sent_folder_id: sent
    draft_folder_id: drafts
    trash_folder_id: trash
"""
    )
    closed = datetime(2026, 1, 5, 9, 0, tzinfo=UTC)
    mark_closed(root / "run", closed)
    desktop = Desktop()
    ensure_thunderbird(
        root, rehearsal=False, desktop=desktop, now=lambda: closed + timedelta(hours=1)
    )
    assert desktop.started == 0
    ensure_thunderbird(
        root, rehearsal=False, desktop=desktop, now=lambda: closed + timedelta(hours=13)
    )
    assert desktop.started == 1
