"""The viewer's read-only pages: each handler answers one `GET /api/...` row of the route table.

They only look up what `views.py` and `pages.py` build, so a new page is one handler here and one
row in `ViewerApp._routes`.
"""

from typing import Any

from chamberlain.agents import AGENT_NAMES, agent_model, agent_name
from chamberlain.surface.viewer import complex_api, pages, preferences_api, views
from chamberlain.surface.viewer.routes import Request


def startup(request: Request) -> dict[str, Any]:
    """The agent that runs the passes and its model: the page names them to the owner."""
    ctx = request.ctx
    return {
        "agent": ctx.agent,
        "agents": AGENT_NAMES,
        "agent_name": agent_name(ctx.agent),
        "model": agent_model(ctx.agent),
        "preferences": preferences_api.current(request),
    }


def uncertain(request: Request) -> dict[str, Any]:
    return views.uncertain(request.ctx)


def calendar(request: Request) -> dict[str, Any]:
    return pages.calendar(request.ctx, request.zone, request.arg("start"), request.arg("until"))


def reports_of_day(request: Request) -> dict[str, Any]:
    return pages.reports_of_day(request.ctx, request.arg("day", "") or "")


def cards(request: Request) -> dict[str, Any]:
    return complex_api.with_complex(request.ctx, pages.cards(request.ctx, request.arg("card")))


def timeline(request: Request) -> dict[str, Any]:
    return pages.timeline(request.ctx, request.zone, request.arg("until"), request.count("days", 7))
