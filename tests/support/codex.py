"""The part every fake Codex Desktop shares."""

from chamberlain.surface.agent.codex import CodexAdapter


class RunningCodex(CodexAdapter):
    """A Codex Desktop that is always running."""

    def ensure_app(self) -> bool:
        return True
