"""The viewer's read-only pages: each handler answers one `GET /api/...` row of the route table.

They only look up what `views.py` and `pages.py` build, so a new page is one handler here and one
row in `ViewerApp._routes`.
"""

from typing import Any

from chamberlain.agents import agent_model, agent_name
from chamberlain.livetest.viewer import recent_runs
from chamberlain.surface.viewer import complex_api, pages, preferences_api, views
from chamberlain.surface.viewer.routes import Request
from chamberlain.writes import permission_tidy


def startup(request: Request) -> dict[str, Any]:
    """The agent that runs the passes and its model: the page names them to the owner."""
    ctx = request.ctx
    return {
        "rehearsal": ctx.rehearsal,
        "agent": ctx.agent,
        "agent_name": agent_name(ctx.agent),
        "model": agent_model(ctx.agent),
        "preferences": preferences_api.current(request),
    }


def overview(request: Request) -> dict[str, Any]:
    return views.overview(request.ctx)


def work(request: Request) -> dict[str, Any]:
    return views.work(request.ctx)


def uncertain(request: Request) -> dict[str, Any]:
    return views.uncertain(request.ctx)


def calendar(request: Request) -> dict[str, Any]:
    return pages.calendar(request.ctx, request.zone, request.arg("start"), request.arg("until"))


def pending_permission_tidy(request: Request) -> dict[str, Any]:
    return {"permission_tidy": permission_tidy.pending(request.ctx)}


def reports_of_day(request: Request) -> dict[str, Any]:
    return pages.reports_of_day(request.ctx, request.arg("day", "") or "")


def cards(request: Request) -> dict[str, Any]:
    return complex_api.with_complex(request.ctx, pages.cards(request.ctx, request.arg("card")))


def timeline(request: Request) -> dict[str, Any]:
    return pages.timeline(request.ctx, request.zone, request.arg("until"), request.count("days", 7))


def activity(request: Request) -> dict[str, Any]:
    return views.activity(request.ctx, request.zone, request.arg("day"))


def live_test(request: Request) -> dict[str, Any]:
    return recent_runs(request.ctx.data_root)


def storage(request: Request) -> dict[str, Any]:
    return views.storage(request.ctx)


def notes(request: Request) -> dict[str, Any]:
    return views.notes(request.ctx)


def run_reports(request: Request) -> dict[str, Any]:
    return views.run_reports(request.ctx, request.match["run"])
