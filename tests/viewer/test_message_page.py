"""Reading an email and opening its attachments in the viewer: behind the key, read only, and an
attachment is never served as anything a browser could run."""

import base64

from viewer_rig import MAIL, Rig

from chamberlain.domain.handles import HandleKind
from chamberlain.memory import refs

PNG = b"\x89PNG\r\n\x1a\n" + b"0" * 20
HTML = b"<html><body><script>alert(1)</script></body></html>"


def mail_with(rig: Rig, *files: tuple[str, bytes]) -> tuple[str, str]:
    """The handle and locator of one unread message with these attachments."""
    locator = rig.fake.mail.add_message(
        MAIL,
        internet_message_id="<page@example.org>",
        subject="Lunch plans",
        sender="alice@example.org",
        body="See https://example.org/menu for the menu.",
        attachments=files,
    )
    return refs.remember(rig.ctx.db, rig.clock, HandleKind.MESSAGE, MAIL, locator), locator


def test_the_message_routes_need_the_key_and_a_read_leaves_the_mail_unread(rig: Rig) -> None:
    handle, locator = mail_with(rig, ("a.png", PNG))
    for path in (f"/api/message/{handle}", f"/api/message/{handle}/attachment?id=a1"):
        assert rig.call("GET", path, token=None).status == 403
        assert rig.call("GET", path, token="wrong").status == 403

    page = rig.call("GET", f"/api/message/{handle}")
    assert page.status == 200
    assert page.body["subject"] == "Lunch plans"
    assert page.body["from"] == "alice@example.org"
    assert "menu" in page.body["body"]
    assert page.body["attachments"] == [{"id": "a1", "name": "a.png", "size": len(PNG)}]
    assert rig.call("GET", f"/api/message/{handle}/attachment?id=a1").status == 200
    assert rig.fake.mail.is_unread(MAIL, locator)


def test_an_attachment_is_shown_by_what_its_bytes_are_never_by_its_name(rig: Rig) -> None:
    handle, _ = mail_with(
        rig,
        ("real.pdf", b"%PDF-1.4 body"),
        ("photo.png", PNG),
        ("invoice.pdf", HTML),
        ("holiday.png", HTML),
        ("blob.bin", b"\x00\x01\x02binary"),
    )
    got = {
        name: rig.call("GET", f"/api/message/{handle}/attachment?id=a{n}").body
        for n, name in enumerate(["real", "photo", "invoice", "holiday", "blob"], start=1)
    }
    assert (got["real"]["view"], got["real"]["type"]) == ("pdf", "application/pdf")
    assert (got["photo"]["view"], got["photo"]["type"]) == ("image", "image/png")
    for name in ("invoice", "holiday", "blob"):
        # HTML named like a PDF or an image gets no viewing type: at most it is shown as text
        assert got[name]["type"] == "application/octet-stream", name
        assert got[name]["view"] in ("text", "file"), name
    assert got["blob"]["view"] == "file"
    assert base64.b64decode(got["invoice"]["data"]) == HTML


def test_a_download_name_is_clean(rig: Rig) -> None:
    handle, _ = mail_with(rig, ('..\\..\\evil/"name".txt\r\n', b"hi"), ("a\u202egpj.exe", b"MZ"))
    name = rig.call("GET", f"/api/message/{handle}/attachment?id=a1").body["name"]
    assert name == "_name_.txt_"  # no path, quote or control character
    disguised = rig.call("GET", f"/api/message/{handle}/attachment?id=a2").body["name"]
    assert disguised == "a_gpj.exe"  # shown reversed it would read as a .jpg


def test_a_message_that_is_gone_says_so_plainly(rig: Rig) -> None:
    handle, _ = mail_with(rig)
    unknown = rig.call("GET", "/api/message/msg_0123456789abcdef")
    rig.fake.world.mail[MAIL].clear()
    moved = rig.call("GET", f"/api/message/{handle}")
    for reply in (unknown, moved):
        assert reply.status == 404
        assert "moved or is gone" in reply.body["message"]
