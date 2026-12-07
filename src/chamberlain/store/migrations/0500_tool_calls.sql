-- One row per tool call, with no content: what the agent-experience tools count (redesign 4.2).
-- It replaces the per-call `tool.call` audit row, which stays in old databases.
CREATE TABLE tool_calls (
    id INTEGER PRIMARY KEY,
    at TEXT NOT NULL,
    session TEXT,
    tool TEXT NOT NULL,
    error_code TEXT,
    error_field TEXT,
    reply_chars INTEGER NOT NULL,
    guidance TEXT NOT NULL DEFAULT '',
    ms INTEGER NOT NULL
) STRICT;
CREATE INDEX tool_calls_at ON tool_calls (at);
