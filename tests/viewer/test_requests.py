"""Reports about Chamberlain in Needs you: the owner submits each or not."""

import pytest
from viewer_rig import Rig

from chamberlain.memory import feedback
from chamberlain.surface.viewer import requests_api


def _save(rig: Rig, title: str) -> str:
    path, _ = feedback.save(
        rig.ctx.data_root, rig.clock, title=title, text="Nothing came back.", session="ses_0123"
    )
    return path.removeprefix("requests/").removesuffix(".md")


def test_a_report_waits_in_needs_you_until_the_owner_submits_or_dismisses_it(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    ids = [_save(rig, "Find misses a sender"), _save(rig, "Slow report")]
    assert rig.call("GET", "/api/owner").body["cards"] == [], "a developer reads them privately"

    monkeypatch.setattr(requests_api, "developer_install", lambda: False)
    cards = rig.call("GET", "/api/owner").body["cards"]
    assert {c["title"] for c in cards} == {"Find misses a sender", "Slow report"}
    assert all("Nothing came back." in c["body"] for c in cards)
    assert not any("ses_0123" in c["body"] for c in cards)

    for report, answer in zip(ids, ("submitted", "dismissed"), strict=True):
        assert rig.call("POST", f"/api/owner/{report}/{answer}", {}).status == 200
        assert rig.call("POST", f"/api/owner/{report}/{answer}", {}).status == 404
    assert rig.call("GET", "/api/owner").body["cards"] == []
    kept = rig.ctx.data_root / "requests" / "done"
    assert len(list(kept.iterdir())) == 2
