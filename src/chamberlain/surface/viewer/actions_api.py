"""The owner's small actions on the viewer: notes to the agent and the permission tidy.

Each handler answers one `POST /api/...` row of the route table.
"""

from typing import Any

from chamberlain.runs.notes import add_note, withdraw_note
from chamberlain.schema.errors import ChamberlainError, ErrorCode
from chamberlain.surface.viewer.routes import Request
from chamberlain.writes import permission_tidy


def decide_permission_tidy(request: Request) -> dict[str, Any]:
    """`POST /api/permission-tidy/<action>/remove|keep`."""
    handle = request.match["action"]
    permission_tidy.decide(request.ctx, handle, remove=request.match["choice"] == "remove")
    return {"resolved": handle}


def post_note(request: Request) -> dict[str, Any]:
    """`POST /api/notes`: a note for the agent, perhaps about one open card."""
    body = request.json
    text, card = body.get("text"), body.get("card")
    if not isinstance(text, str):
        raise ChamberlainError(ErrorCode.REQUEST_INVALID, "Give the note text.")
    if "card" in body and not isinstance(card, str):
        raise ChamberlainError(ErrorCode.REQUEST_INVALID, "Choose an open card.")
    return {"id": add_note(request.ctx, text, card=card)}


def withdraw(request: Request) -> dict[str, Any]:
    """`POST /api/notes/<id>/withdraw`."""
    note = int(request.match["note"])
    withdraw_note(request.ctx, note)
    return {"withdrawn": note}
