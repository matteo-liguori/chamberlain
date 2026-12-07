"""The owner's answer to the permission tidy: one `POST /api/permission-tidy/...` row."""

from typing import Any

from chamberlain.surface.viewer.routes import Request
from chamberlain.writes import permission_tidy


def decide_permission_tidy(request: Request) -> dict[str, Any]:
    """`POST /api/permission-tidy/<action>/remove|keep`."""
    handle = request.match["action"]
    permission_tidy.decide(request.ctx, handle, remove=request.match["choice"] == "remove")
    return {"resolved": handle}
