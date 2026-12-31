"""Bug reports and feature requests about Chamberlain, in Needs you: the owner submits each or not.

The assistant saves one with `keep` kind `request`. Its card shows the text to check and edit, and
Submit opens the project's issue form in the browser with that text filled in, so nothing leaves
this computer before the owner sends the form. A developer's own installation reads the reports
with `chamberlain requests` instead (the developer package), so there they make no card.
"""

import re
from functools import cache
from importlib.metadata import entry_points
from typing import Any, Final

from chamberlain.app.context import Context
from chamberlain.domain.actors import OWNER_ACTOR
from chamberlain.memory import feedback
from chamberlain.surface.runner import COMMANDS_GROUP
from chamberlain.surface.viewer.routes import Request

REPORT: Final = r"[a-z0-9-]{1,80}"
_PRIVATE_LINES = re.compile(r"^- session: .*\n", re.M)


@cache
def developer_install() -> bool:
    """Whether the developer package is here, which reads the reports itself."""
    return bool(entry_points(group=COMMANDS_GROUP))


def cards(ctx: Context) -> list[dict[str, Any]]:
    if developer_install():
        return []
    return [
        {
            "handle": entry.id,
            "kind": "request",
            "title": entry.title,
            "since": entry.date,
            "body": _PRIVATE_LINES.sub("", entry.text),
        }
        for entry in feedback.open_requests(ctx.data_root)
    ]


def close(request: Request) -> dict[str, Any]:
    """`POST /api/owner/<report>/submitted|dismissed`: its card goes; the file is kept in `done`."""
    ctx, submitted = request.ctx, request.match["response"] == "submitted"
    feedback.finish(ctx.data_root, request.match["report"])
    said = "opened on GitHub to submit" if submitted else "not submitted"
    ctx.services.audit.append(
        actor=OWNER_ACTOR,
        kind=f"owner.request.{request.match['response']}",
        subject=None,
        summary=f"A report about Chamberlain was {said}.",
    )
    return {
        "message": "The form is open in your browser. Press Create there to send it."
        if submitted
        else "Not submitted."
    }
