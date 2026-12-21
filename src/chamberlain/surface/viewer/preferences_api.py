"""The viewer's remembered choices (voices, theme, speed) and the pass agent, in the profile.

They live in `viewer:` of `config/connections.yaml` (docs/configuration.md), not in the browser,
because the viewer starts on a new port, and so a new browser origin, at every launch. The page
reads them from `/api/startup` and saves a change with `POST /api/preferences`.
"""

from typing import Any

from chamberlain.agents import AGENT_NAMES, agent_model, agent_name
from chamberlain.connections.load import load_connections, set_agent, set_viewer_preferences
from chamberlain.runs import dispatch as dispatch_policy
from chamberlain.schema.errors import ChamberlainError, ErrorCode
from chamberlain.store.db import transaction
from chamberlain.surface.viewer.routes import Request


def current(request: Request) -> dict[str, str | None]:
    """The choices now in the profile; None where the owner has not chosen. The external voice's
    address comes too, so the page offers that voice only when there is one."""
    viewer = load_connections(request.ctx.data_root).viewer
    return {
        "voice": viewer.voice,
        "theme": viewer.theme,
        "reading_speed": viewer.reading_speed,
        "read_aloud": viewer.read_aloud,
        "read_aloud_server": viewer.read_aloud_server,
    }


def save(request: Request) -> dict[str, Any]:
    """Store each choice in the body (`{"voice": "local"}`); an unknown name or value is refused."""
    choices = request.json
    if not choices:
        raise ChamberlainError(ErrorCode.REQUEST_INVALID, "Name a preference to save.")
    for name, value in choices.items():
        if not isinstance(value, str):
            raise ChamberlainError(ErrorCode.REQUEST_INVALID, f"{name} must be a word.", field=name)
    set_viewer_preferences(request.ctx.data_root, choices)
    return {}


def switch_agent(request: Request) -> dict[str, Any]:
    """`POST /api/agent` (`{"agent": "claude"}`): what `chamberlain agent <name>` does. A pass
    queued in the old agent's chat is released, so the next tick sends it to the new one."""
    name = request.json.get("agent")
    if name not in AGENT_NAMES:
        raise ChamberlainError(
            ErrorCode.REQUEST_INVALID, f"Choose one of {', '.join(AGENT_NAMES)}.", field="agent"
        )
    ctx = request.ctx
    changed = set_agent(ctx.data_root, name)
    if changed:
        with transaction(ctx.db):
            dispatch_policy.release_for_switch(ctx)
    return {
        "agent": name,
        "agent_name": agent_name(name),
        "model": agent_model(name),
        "changed": changed,
    }
