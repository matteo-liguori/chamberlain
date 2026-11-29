"""A quiet permission event through start, open, card and the gated viewer (G-27)."""

from datetime import timedelta

from viewer_rig import MAIL, Rig

from chamberlain.domain.events import EventKind
from chamberlain.domain.grants import GrantState
from chamberlain.limits import GRANT_TIDY_DAYS
from chamberlain.writes import tidy_kept as permission_tidy


def test_g27_one_tidy_window_and_owner_choices_follow_the_stored_grant(rig: Rig) -> None:
    def tool(name: str, **args: object):  # type: ignore[no-untyped-def]
        response = rig.app.call(name, args).model_dump(mode="json", exclude_none=True)
        assert response["ok"], response.get("error")
        return response

    def grant(recipient: str) -> str:
        proposed = tool(
            "propose",
            session=session,
            standing={
                "source": MAIL,
                "intent_kinds": ["mail.send"],
                "title": "Send updates",
                "recipients": [recipient],
                "max_per_day": 5,
            },
        )["data"]
        handle = proposed["grant"]
        assert (
            rig.call(
                "POST",
                f"/api/grants/{handle}/confirm",
                {"content_sha256": proposed["content_sha256"]},
            ).status
            == 200
        )
        return handle

    def use(who: str, subject: str, session: str) -> None:
        proposed = tool(
            "propose",
            session=session,
            intent={
                "kind": "mail.send",
                "source": MAIL,
                "to": [who],
                "subject": subject,
                "body": "Update.",
            },
        )["data"]
        assert proposed["ready"]
        tool("do", session=session, operation=proposed["operation"])

    # Existing operations can predate the first tidy tick after an upgrade.
    old_instant = rig.clock.now() - timedelta(days=2)
    rig.clock.set(old_instant)
    start = tool("start", agent="permissions")
    session = start["data"]["session"]
    used = grant("one@example.org")
    never_used = grant("two@example.org")
    use("one@example.org", "Old update", session)
    rig.clock.advance(hours=48)
    # The test models the feature becoming available after the existing operation.
    rig.ctx.db.execute("DELETE FROM system_state WHERE key = 'attention.grant_tidy_at'")
    seed = tool("start", agent="tidy setup")
    early_session = seed["data"]["session"]
    card = tool(
        "card", session=early_session, op="create", fields={"title": "Standing permissions"}
    )["data"]["card"]["handle"]
    rig.clock.advance(hours=24 * 20)
    edge = tool("start", agent="too soon")
    assert not any(item["kind"] == EventKind.GRANT_TIDY_DUE for item in edge["data"]["work"])
    use("one@example.org", "Recent update", edge["data"]["session"])
    rig.clock.advance(hours=24)

    fresh = tool("start", agent="permission tidy")
    fresh_session = fresh["data"]["session"]
    work = [item for item in fresh["data"]["work"] if item["kind"] == EventKind.GRANT_TIDY_DUE]
    assert len(work) == 1
    assert any(line["id"] == "grant.tidy" for line in fresh["guidance"])
    next_call = work[0]["next"]
    detail = tool(next_call["tool"], session=fresh_session, **next_call["args"])["data"]
    shown = detail["content"]["text"]
    assert f"({used}): 1 uses" in shown
    assert f"({never_used}): 0 uses" in shown

    # A tempting ordinary owner action and the actual suggestion have the same title.
    plain = tool(
        "card",
        session=fresh_session,
        op="add_action",
        card=card,
        action_fields={
            "title": "Remove permission: Send updates?",
            "for_owner": True,
        },
    )["data"]["card"]["actions"][0]["handle"]
    added = tool(
        "card",
        session=fresh_session,
        op="add_action",
        card=card,
        action_fields={
            "permission_grant": never_used,
        },
    )["data"]["card"]["actions"]
    held = next(a["handle"] for a in added if a.get("permission_grant") == never_used)
    pending = rig.call("GET", "/api/report").body["permission_tidy"]
    assert {item["action"]: item["grant"] for item in pending} == {held: never_used}
    assert rig.call("POST", f"/api/permission-tidy/{plain}/remove", {}).status != 200
    assert rig.call("POST", f"/api/permission-tidy/{held}/keep", {}, origin=None).status == 403

    before = rig.engine().grants.get(never_used)
    assert rig.call("POST", f"/api/permission-tidy/{held}/keep", {}).status == 200
    assert rig.engine().grants.get(never_used) == before
    assert permission_tidy.kept_recently(rig.ctx, never_used)
    # Keep means leave it alone: it is not put before the owner again for 60 days.
    again = rig.app.call(
        "card",
        {
            "session": fresh_session,
            "op": "add_action",
            "card": card,
            "action_fields": {"permission_grant": never_used},
        },
    )
    assert not again.ok
    added = tool(
        "card",
        session=fresh_session,
        op="add_action",
        card=card,
        action_fields={"permission_grant": used},
    )["data"]["card"]["actions"]
    held = next(a["handle"] for a in added if a.get("permission_grant") == used)
    assert rig.call("POST", f"/api/permission-tidy/{held}/remove", {}).status == 200
    assert rig.engine().grants.get(used).state is GrantState.REVOKED
    assert rig.engine().grants.get(never_used).state is GrantState.ACTIVE
    assert rig.call("GET", "/api/permission-tidy").body["permission_tidy"] == []
    assert [
        row["kind"]
        for row in rig.rows(
            "SELECT kind FROM audit_log WHERE actor = 'human:viewer' AND subject = ? ORDER BY seq",
            never_used,
        )
    ][-1:] == ["grant.tidy_kept"]
    kept_at = rig.clock.now()

    tool("next", session=fresh_session, handled=[work[0]["event"]])
    rig.clock.advance(hours=24)
    tomorrow = tool("start", agent="no repeat")
    assert not any(item["kind"] == EventKind.GRANT_TIDY_DUE for item in tomorrow["data"]["work"])
    rig.clock.advance(hours=24 * (GRANT_TIDY_DAYS - 1))
    again = tool("start", agent="next tidy")
    # The only live permission left is the one the owner just kept: nothing to tidy yet.
    assert not any(item["kind"] == EventKind.GRANT_TIDY_DUE for item in again["data"]["work"])
    # Sixty days after Keep, the permission may be suggested again.
    rig.clock.set(kept_at + timedelta(days=59))
    assert permission_tidy.kept_recently(rig.ctx, never_used)
    rig.clock.set(kept_at + timedelta(days=61))
    assert not permission_tidy.kept_recently(rig.ctx, never_used)
