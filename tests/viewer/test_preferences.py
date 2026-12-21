"""The viewer's remembered choices are kept in the owner's profile, not in the browser, so a new
viewer launch (a new port, a new origin) still has them."""

from viewer_rig import Rig

from chamberlain.connections.load import load_connections, profile_path

PROFILE = """\
# my own notes
version: 1
timezone: Europe/London   # keep this comment

viewer:
  open_on_start: true     # and this one
"""


def test_a_saved_choice_lands_in_the_profile_with_its_comments_and_a_bad_one_is_refused(
    rig: Rig,
) -> None:
    path = profile_path(rig.ctx.data_root)
    path.parent.mkdir(parents=True)
    path.write_text(PROFILE, encoding="utf-8")

    chosen = {"voice": "browser", "theme": "dark", "reading_speed": "slow", "read_aloud": "server"}
    saved = rig.call("POST", "/api/preferences", chosen)
    assert saved.status == 200, saved.body
    text = path.read_text(encoding="utf-8")
    for kept in ("# my own notes", "# keep this comment", "# and this one", "open_on_start: true"):
        assert kept in text
    assert "voice: browser" in text
    assert "theme: dark" in text

    # A new viewer launch reads them back from the profile at start-up.
    preferences = rig.call("GET", "/api/startup").body["preferences"]
    assert preferences == {**chosen, "read_aloud_server": None}

    # A bad value, an unknown name, a viewer setting that is not a preference (the model would
    # accept "true" for it), a non-word, nothing, and one bad value beside a good one.
    refused_bodies: tuple[dict[str, object], ...] = (
        {"voice": "cloud"},
        {"colour": "red"},
        {"open_on_start": "true"},
        {"read_aloud_server": "http://127.0.0.1:1"},  # where the report's text goes: owner only
        {"theme": 3},
        {},
        {"voice": "local", "theme": "bogus"},
    )
    for refused in refused_bodies:
        reply = rig.call("POST", "/api/preferences", refused)
        assert reply.status == 400, (refused, reply.body)
    assert path.read_text(encoding="utf-8") == text


def test_the_owner_switches_the_pass_agent_from_the_viewer_with_the_token_only(rig: Rig) -> None:
    path = profile_path(rig.ctx.data_root)
    path.parent.mkdir(parents=True)
    path.write_text(PROFILE, encoding="utf-8")
    root = rig.ctx.data_root

    assert rig.call("POST", "/api/agent", {"agent": "claude"}, token=None).status == 403
    assert load_connections(root).tick.agent == "codex"

    switched = rig.call("POST", "/api/agent", {"agent": "claude"})
    assert switched.status == 200, switched.body
    assert switched.body["changed"] is True
    assert load_connections(root).tick.agent == "claude"
    assert rig.viewer.agent_switched  # the server reopens the store before the next request
