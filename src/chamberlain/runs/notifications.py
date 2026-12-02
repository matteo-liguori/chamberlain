"""Find recent owner asks and announce them once per finished pass on Windows."""

# ruff: noqa: E501
# Windows PowerShell requires WinRT assembly-qualified type literals on single lines.
import base64
import json
import logging
import os
import re
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path

from chamberlain.app.context import Context
from chamberlain.domain.timefmt import minus, ts
from chamberlain.procflags import NO_WINDOW
from chamberlain.runs import repo
from chamberlain.schema.safelog import log_failure
from chamberlain.store.db import transaction

log = logging.getLogger("chamberlain.runs.notifications")
_LOOKBACK_HOURS = 24
CountStandaloneAsks = Callable[[Context, str, str, str], int]
_TOAST_SCRIPT = r"""
$ErrorActionPreference = 'Stop'
[Console]::InputEncoding = [System.Text.UTF8Encoding]::new($false)
$message = [Console]::In.ReadToEnd() | ConvertFrom-Json
$appId = Get-StartApps |
    Where-Object { $_.AppID -like '*\WindowsPowerShell\v1.0\powershell.exe' } |
    Select-Object -First 1 -ExpandProperty AppID
if (-not $appId) { throw 'Windows PowerShell has no registered Start menu identity.' }
$manager = [Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType=WindowsRuntime]
$document = [Windows.Data.Xml.Dom.XmlDocument, Windows.Data.Xml.Dom.XmlDocument, ContentType=WindowsRuntime]::new()
$document.LoadXml(@'
<toast><visual><binding template="ToastGeneric">
<text/><text/><text placement="attribution">Chamberlain</text>
</binding></visual></toast>
'@)
$nodes = $document.GetElementsByTagName('text')
$null = $nodes.Item(0).AppendChild($document.CreateTextNode($message.title))
$null = $nodes.Item(1).AppendChild($document.CreateTextNode($message.body))
$toast = [Windows.UI.Notifications.ToastNotification, Windows.UI.Notifications, ContentType=WindowsRuntime]::new($document)
$manager::CreateToastNotifier($appId).Show($toast)
"""


def _show_windows_toast(title: str, body: str) -> None:
    powershell = Path(os.environ.get("SYSTEMROOT", r"C:\Windows")) / (
        "System32/WindowsPowerShell/v1.0/powershell.exe"
    )
    command = base64.b64encode(_TOAST_SCRIPT.encode("utf-16-le")).decode("ascii")
    subprocess.run(
        [str(powershell), "-NoProfile", "-NonInteractive", "-EncodedCommand", command],
        input=json.dumps({"title": title, "body": body}).encode("utf-8"),
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        creationflags=NO_WINDOW,
        timeout=10,
        check=True,
    )


def _pass_title(schedule: str) -> str:
    label = re.sub(r"[._-]+", " ", schedule).strip().capitalize() or "Scheduled"
    return label if label.casefold() == "pass" or label.endswith(" pass") else f"{label} pass"


def _ask_count(
    ctx: Context,
    run: repo.CompletedOwnerPass,
    standalone_asks: CountStandaloneAsks | None,
    now: str,
) -> int:
    count = repo.new_open_owner_action_count(ctx.db, run.handle, now)
    if standalone_asks is not None:
        count += standalone_asks(ctx, run.session, run.started_at, run.finished_at)
    return count


def pending_owner_passes(ctx: Context, *, standalone_asks: CountStandaloneAsks) -> dict[str, int]:
    """Recent finished passes with a new ask still waiting in the viewer."""
    now = ctx.clock.now()
    current = ts(now)
    passes = repo.completed_owner_passes(ctx.db, minus(now, hours=_LOOKBACK_HOURS), current)
    return {
        run.handle: count
        for run in passes
        if (count := _ask_count(ctx, run, standalone_asks, current))
    }


def notify_owner_passes(
    ctx: Context,
    *,
    standalone_asks: CountStandaloneAsks | None = None,
    show: Callable[[str, str], None] = _show_windows_toast,
    platform: str | None = None,
) -> int:
    """Announce newly pending asks once per completed pass, from the operator tick."""
    if not ctx.notify_owner_on_pass or ctx.rehearsal or (platform or sys.platform) != "win32":
        return 0
    now = ctx.clock.now()
    current = ts(now)
    candidates = repo.completed_owner_passes(
        ctx.db, minus(now, hours=_LOOKBACK_HOURS), current, unchecked_toast_only=True
    )
    sent = 0
    for run in candidates:
        with transaction(ctx.db):
            if not repo.claim_owner_toast(ctx.db, run.handle, current):
                continue
            count = _ask_count(ctx, run, standalone_asks, current)
        if count:
            body = "1 thing needs you" if count == 1 else f"{count} things need you"
            try:
                show(_pass_title(run.schedule), body)
                sent += 1
            except (OSError, subprocess.SubprocessError):
                # Windows may have accepted the toast before an interrupted caller noticed.
                log_failure(log, "showing the owner notification for %s failed", run.handle)
    return sent
