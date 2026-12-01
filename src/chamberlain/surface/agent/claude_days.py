"""The Claude session of each profile day, and the `Thread` shape the dispatcher works with."""

from datetime import date, datetime
from pathlib import Path
from uuid import uuid4

from chamberlain.app.context import Context
from chamberlain.dataroot import AGENTS_DIR
from chamberlain.store.schema import CLAUDE_DAYS_KEY
from chamberlain.surface.agent import transcript
from chamberlain.surface.agent.codex import Thread
from chamberlain.surface.agent.days import RETENTION, registry, write_registry


def session_for(ctx: Context, day: date) -> str:
    """The day's session ID. A day with none gets a fresh one, kept for the next turn: the
    session itself comes into being with its first turn. Call inside the claim's transaction."""
    mapping = registry(ctx, CLAUDE_DAYS_KEY)
    if (known := mapping.get(day)) is not None:
        return known
    kept = {d: s for d, s in mapping.items() if day - d < RETENTION}
    kept[day] = str(uuid4())
    write_registry(ctx, kept, CLAUDE_DAYS_KEY)
    return kept[day]


def as_thread(ctx: Context, session: str, now: datetime) -> Thread:
    """The session in the dispatcher's terms: its ID, the agent's folder and its transcript."""
    folder = ctx.data_root / AGENTS_DIR / "claude"
    return Thread(
        session,
        folder,
        transcript.find(session) or Path(folder, f"{session}.jsonl"),
        now,
        "claude",
        None,
        None,
    )
