"""The part every fake Codex Desktop shares."""

from chamberlain.app.context import Context
from chamberlain.surface.agent.codex import CodexAdapter, Thread


def desktop_thread(ctx: Context) -> Thread:
    """The day chat of an app that dispatches passes."""
    return Thread(
        "1b7a82c0-cbf9-415d-8421-c411b1f45100",
        ctx.data_root,
        ctx.data_root / "rollout.jsonl",
        ctx.clock.now(),
        "vscode",
        "Codex Desktop",
        None,
    )


class RunningCodex(CodexAdapter):
    """A Codex Desktop that is always running."""

    def ensure_app(self) -> bool:
        return True
