"""The owner's side of larger card limits: see the requests, approve, decline or take one back.

The front page's report reply carries the waiting requests (`pending`); the owner answers with
`POST /api/complex/<card>/approve|decline|revoke`, behind the viewer's usual gate (token, Origin,
JSON body). The agent's tools never reach this module: only the viewer's WSGI app calls it, so the
agent cannot approve its own request.
"""

from typing import Any

from chamberlain.app.context import Context
from chamberlain.limits import COMPLEX_CARD_MAX_CHARS, COMPLEX_POSITION_MAX
from chamberlain.memory import repo as memory
from chamberlain.memory.complex_cards import ComplexCards
from chamberlain.surface.viewer.routes import Request


def pending(ctx: Context) -> list[dict[str, Any]]:
    """Requests for a larger card waiting for the owner, for the front page's Needs you."""
    return [
        {
            "card": str(row["card"]),
            "title": str(row["title"]),
            "reason": str(row["reason"]),
            "requested_at": str(row["requested_at"]),
            "position_max": COMPLEX_POSITION_MAX,
            "card_max": COMPLEX_CARD_MAX_CHARS,
        }
        for row in memory.complex_rows(ctx.db, "pending")
    ]


def with_complex(ctx: Context, page: dict[str, Any]) -> dict[str, Any]:
    """Mark each card of the cards page that is (or asked to be) complex, and why."""
    states = {
        str(r["card"]): (str(r["state"]), str(r["reason"]))
        for state in ("pending", "approved")
        for r in memory.complex_rows(ctx.db, state)
    }
    for item in page["cards"]:
        found = states.get(item["handle"])
        item["complex"] = None if found is None else {"state": found[0], "reason": found[1]}
    return page


def decide(request: Request) -> dict[str, Any]:
    """Apply one answer. The audit row is written by the service, in the same transaction."""
    ctx = request.ctx
    card, action = request.match["card"], request.match["action"]
    service = ComplexCards(ctx.db, ctx.clock, ctx.services.audit)
    if action == "approve":
        service.approve(card)
        return {"card": card, "state": "approved"}
    if action == "decline":
        service.decline(card)
        return {"card": card, "state": "declined"}
    return {"card": card, "state": "revoked", "over_normal_limit": service.revoke(card)}
