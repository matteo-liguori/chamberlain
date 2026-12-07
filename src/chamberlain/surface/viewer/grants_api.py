"""The grant rows of the route table: the owner's view of, and answer to, each grant (G-19).

The business functions are the writes track's `writes.confirm`; these handlers only read the
request for them.
"""

from typing import Any

from chamberlain.surface.viewer.routes import Request
from chamberlain.writes.confirm import grant_action, grant_detail, list_grants


def listing(request: Request) -> dict[str, Any]:
    """`GET /api/grants?state=`."""
    return {"grants": list_grants(request.ctx, request.query.get("state", []))}


def show(request: Request) -> dict[str, Any]:
    """`GET /api/grants/<handle>`: exactly what would be authorised, with its hash."""
    return grant_detail(request.ctx, request.match["handle"])


def act(request: Request) -> dict[str, Any]:
    """`POST /api/grants/<handle>/confirm|decline|revoke|keep`."""
    return grant_action(
        request.ctx, request.match["handle"], request.match["action"], request.json, request.policy
    )
