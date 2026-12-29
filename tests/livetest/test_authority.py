"""The runner sends only to the owner's own addresses and has no way to approve anything."""

import ast
from pathlib import Path

from chamberlain_dev.livetest.fakeworld import FAKE_MAIL_B, FakeLab
from chamberlain_dev.livetest.model import Status
from chamberlain_dev.livetest.runner import RunOptions, execute

LIVETEST = Path(__file__).resolve().parents[2] / "dev" / "src" / "chamberlain_dev" / "livetest"
FORBIDDEN_NAMES = {
    "confirm_grant",
    "decline_grant",
    "revoke_grant",
    "keep_grant",
    "resolve_operation",
    "grant_action",
    "Engine",
}


def test_the_runner_cannot_confirm() -> None:
    """No module of the package imports the confirmation code or the engine."""
    offenders: list[str] = []
    for path in sorted(LIVETEST.glob("*.py")):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.ImportFrom):
                names = [node.module or "", *[a.name for a in node.names]]
            elif isinstance(node, ast.Import):
                names = [a.name for a in node.names]
            elif isinstance(node, ast.Name):
                names = [node.id]
            elif isinstance(node, ast.Attribute):
                names = [node.attr]
            else:
                continue
            offenders += [
                f"{path.name}: {name}"
                for name in names
                if name.startswith("chamberlain.safety.approvals") or name in FORBIDDEN_NAMES
            ]
    assert not offenders


def test_a_run_stops_before_doing_anything_when_an_address_is_not_the_owners(lab: FakeLab) -> None:
    moved = lab.config.mail[FAKE_MAIL_B].model_copy(update={"address": "new.b@lab.example.test"})
    changed = lab.config.model_copy(update={"mail": {**lab.config.mail, FAKE_MAIL_B: moved}})
    report = execute(lab.app, lab.env, changed, RunOptions())
    assert "new.b@lab.example.test" in report.stopped
    assert all(r.status is Status.SKIPPED for r in report.results)
    assert lab.provider.dispatch_log == []
    assert all(not messages for messages in lab.provider.world.mail.values())
