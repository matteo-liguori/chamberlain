"""The viewer's remembered choices (voice engine, theme), kept in the owner's profile.

They live in `viewer:` of `config/connections.yaml` (docs/configuration.md), not in the browser,
because the viewer starts on a new port, and so a new browser origin, at every launch. The page
reads them from `/api/startup` and saves a change with `POST /api/preferences`.
"""

from typing import Any

from chamberlain.connections.load import load_connections, set_viewer_preferences
from chamberlain.schema.errors import ChamberlainError, ErrorCode
from chamberlain.surface.viewer.routes import Request


def current(request: Request) -> dict[str, str | None]:
    """The choices now in the profile; None where the owner has not chosen."""
    viewer = load_connections(request.ctx.data_root).viewer
    return {"voice": viewer.voice, "theme": viewer.theme}


def read(request: Request) -> dict[str, Any]:
    return {"preferences": current(request)}


def save(request: Request) -> dict[str, Any]:
    """Store each choice in the body (`{"voice": "local"}`); an unknown name or value is refused."""
    choices = request.json
    if not choices:
        raise ChamberlainError(ErrorCode.REQUEST_INVALID, "Name a preference to save.")
    for name, value in choices.items():
        if not isinstance(value, str):
            raise ChamberlainError(ErrorCode.REQUEST_INVALID, f"{name} must be a word.", field=name)
    set_viewer_preferences(request.ctx.data_root, choices)
    return read(request)
