"""Paired devices on the owner's tailnet: what the gate must refuse and what the log must say."""

from pathlib import Path
from typing import Any

import pytest
from viewer_rig import Rig

from chamberlain.dataroot import VIEWER_DEVICES_FILE, VIEWER_PAGE_FILE
from chamberlain.surface.viewer import presence
from chamberlain.surface.viewer.devices_api import CODE_SECONDS, Devices
from support.stored import audit_rows
from support.wsgi import Response

TAILNET = "pc.example-tailnet.ts.net"
HTTPS = f"https://{TAILNET}"


class Tailnet:
    """A rig whose viewer has the tailnet on, and calls made the way `tailscale serve` forwards
    them: from loopback, with the tailnet name as Host."""

    def __init__(self, rig: Rig) -> None:
        self.rig = rig
        self.seconds = 1000.0
        self.file = rig.ctx.data_root / "run" / VIEWER_DEVICES_FILE
        rig.serve(devices=self.devices())

    def devices(self) -> Devices:
        return Devices(self.file, TAILNET, lambda: self.seconds)

    def pc(self, method: str, path: str, body: dict[str, Any] | None = None) -> Response:
        return self.rig.call(method, path, body)

    def device(
        self, key: str, method: str, path: str, body: dict[str, Any] | None = None
    ) -> Response:
        return self.rig.call(method, path, body, token=key, host=TAILNET, origin=HTTPS)

    def pair(self, name: str = "Phone") -> str:
        link = self.pc("POST", "/api/devices/pair", {}).body["link"]
        reply = self.rig.call(
            "POST",
            "/api/pair",
            {"code": link.split("#pair=")[1], "name": name},
            token=None,
            host=TAILNET,
            origin=HTTPS,
        )
        assert reply.status == 200, reply.body
        return str(reply.body["key"])


def test_with_the_tailnet_off_its_name_is_refused_everywhere(rig: Rig) -> None:
    for call in (
        rig.call("GET", "/", token=None, host=TAILNET),
        rig.call("GET", "/api/uncertain", host=TAILNET),
        rig.call("POST", "/api/presence", {}, host=TAILNET, origin=HTTPS),
        rig.call(
            "POST",
            "/api/pair",
            {"code": "x" * 22, "name": "Phone"},
            token=None,
            host=TAILNET,
            origin=HTTPS,
        ),
        rig.call("POST", "/api/devices/pair", {}),
    ):
        assert call.status in (400, 403)
    assert rig.call("POST", "/api/presence", {}, origin=HTTPS).status == 403


def test_an_unpaired_or_revoked_device_is_refused_and_the_files_hold_no_key(rig: Rig) -> None:
    net = Tailnet(rig)
    assert net.device("not-a-key", "GET", "/api/uncertain").status == 403
    assert net.device(rig.token, "GET", "/api/uncertain").status == 403, (
        "the launch token is not a key"
    )
    key = net.pair()
    assert net.device(key, "GET", "/api/uncertain").status == 200
    assert key not in net.file.read_text(encoding="utf-8"), "only a hash is kept"
    rig.serve(devices=net.devices())  # a restart keeps the device
    assert net.device(key, "GET", "/api/uncertain").status == 200
    assert net.device(key, "GET", "/api/devices").status == 400, "a device cannot manage devices"
    assert net.device(key, "POST", "/api/devices/pair", {}).status == 400
    listed = net.pc("GET", "/api/devices").body["devices"]
    assert [d["name"] for d in listed] == ["Phone"]
    assert "key_sha256" not in listed[0]
    assert net.pc("POST", f"/api/devices/{listed[0]['id']}/revoke", {}).status == 200
    assert net.device(key, "GET", "/api/uncertain").status == 403
    rig.serve(devices=net.devices())
    assert net.device(key, "GET", "/api/uncertain").status == 403, "revoked for good"


def test_a_pairing_code_works_once_and_expires(rig: Rig) -> None:
    net = Tailnet(rig)

    def trade(code: str) -> Response:
        body = {"code": code, "name": "Laptop"}
        return rig.call("POST", "/api/pair", body, token=None, host=TAILNET, origin=HTTPS)

    first = net.pc("POST", "/api/devices/pair", {}).body["link"].split("#pair=")[1]
    assert trade(first).status == 200
    assert trade(first).status == 400, "used"
    late = net.pc("POST", "/api/devices/pair", {}).body["link"].split("#pair=")[1]
    net.seconds += CODE_SECONDS + 1
    assert trade(late).status == 400, "expired"
    assert trade("guess" * 5).status == 400
    # pairing is for the tailnet name only, and needs the tailnet origin
    fresh = net.pc("POST", "/api/devices/pair", {}).body["link"].split("#pair=")[1]
    body = {"code": fresh, "name": "Laptop"}
    assert rig.call("POST", "/api/pair", body, token=None).status == 403
    assert rig.call("POST", "/api/pair", body, token=None, host=TAILNET).status == 403
    assert trade(fresh).status == 200


def test_a_new_pairing_code_cancels_all_but_the_previous_one(rig: Rig) -> None:
    net = Tailnet(rig)

    def trade(code: str) -> int:
        body = {"code": code, "name": "Phone"}
        return rig.call("POST", "/api/pair", body, token=None, host=TAILNET, origin=HTTPS).status

    codes = [
        net.pc("POST", "/api/devices/pair", {}).body["link"].split("#pair=")[1] for _ in range(3)
    ]
    assert [trade(c) for c in codes] == [400, 200, 200], "only the newest two are kept"


def test_a_device_key_is_refused_on_the_loopback_origin(rig: Rig) -> None:
    net = Tailnet(rig)
    key = net.pair()
    assert rig.call("GET", "/api/uncertain", token=key).status == 403
    assert rig.call("POST", "/api/presence", {}, token=key).status == 403
    assert rig.call("POST", "/api/presence", {}, token=key, host=TAILNET).status == 403, "Origin"


def test_an_approval_from_a_device_is_logged_with_its_name_and_never_its_key(rig: Rig) -> None:
    net = Tailnet(rig)
    key = net.pair("Kitchen phone")
    proposal = rig.proposal()
    handle = proposal.grant.handle  # type: ignore[union-attr]
    reply = net.device(
        key, "POST", f"/api/grants/{handle}/decline", {"content_sha256": proposal.content_sha256}
    )
    assert reply.status == 200
    rows = audit_rows(rig.ctx.db)
    from_device = [r for r in rows if r.kind == "viewer.device_request"]
    assert len(from_device) == 1
    assert "Kitchen phone" in from_device[0].summary
    assert handle in from_device[0].summary
    assert all(key not in f"{r.summary} {r.payload_sha256}" for r in rows)


def test_a_revoke_that_cannot_be_saved_says_so_and_can_be_tried_again(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    net = Tailnet(rig)
    key = net.pair()
    path = f"/api/devices/{net.pc('GET', '/api/devices').body['devices'][0]['id']}/revoke"

    def locked(self: Path, target: Path) -> None:
        raise PermissionError("in use")

    with monkeypatch.context() as patch:
        patch.setattr(Path, "replace", locked)
        assert net.pc("POST", path, {}).status != 200
    assert net.pc("POST", path, {}).status == 200
    rig.serve(devices=net.devices())
    assert net.device(key, "GET", "/api/uncertain").status == 403


def test_a_phones_page_does_not_stand_for_the_pcs_window(rig: Rig) -> None:
    """Else closing it on the phone closes and reopens the PC's window, losing typed text."""
    net = Tailnet(rig)
    key = net.pair()
    root = rig.ctx.data_root
    presence.queue_grant(root, "grant_0123456789ab")
    assert net.device(key, "POST", "/api/presence", {}).body["grant"] is None
    seen = root / "run" / VIEWER_PAGE_FILE
    assert not seen.exists()
    assert net.pc("POST", "/api/presence", {}).body["grant"] == "grant_0123456789ab"
    net.device(key, "POST", "/api/presence", {"closed": True})
    assert seen.exists()
