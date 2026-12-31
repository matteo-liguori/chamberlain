"""Stable audit identities: the owner in the viewer, and an agent session."""

OWNER_ACTOR = "human:viewer"


def agent_actor(session: str | None) -> str:
    return f"agent:{session or 'none'}"
