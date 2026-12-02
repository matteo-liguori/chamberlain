"""The agents Chamberlain can run with, and the one place that names them.

`tick.agent` (`chamberlain agent`) picks one. Anything that tells the owner or the agent which
app is in use takes the name from here, so a new agent is one new entry in `AGENT_NAMES` and in
`AgentId`. Code that really is one agent's (the Codex adapter, the Claude session files) keeps
its own name.
"""

from typing import Literal, get_args

AgentId = Literal["codex", "claude"]

AGENT_NAMES: dict[AgentId, str] = {"codex": "Codex", "claude": "Claude"}
"""Agent id to the name the owner knows its app by."""

assert tuple(AGENT_NAMES) == get_args(AgentId), "AgentId and AGENT_NAMES list the same agents"

DEFAULT_AGENT: AgentId = "codex"

CLAUDE_MODEL = "sonnet"
CODEX_MODEL = "gpt-6.2-sol"
"""The one model policy: the passes, the day chat, the rehearsal default and the page all read
these. A chat keeps the model it was created with, so the day chat names the model rather than
taking whatever the agent's own default is that day."""


def agent_model(agent: AgentId) -> str:
    return CLAUDE_MODEL if agent == "claude" else CODEX_MODEL


def agent_name(agent: AgentId) -> str:
    return AGENT_NAMES[agent]
