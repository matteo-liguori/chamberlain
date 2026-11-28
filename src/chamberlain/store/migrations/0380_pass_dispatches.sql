ALTER TABLE schedules ADD COLUMN paused INTEGER NOT NULL DEFAULT 0 CHECK (paused IN (0, 1));

CREATE TABLE pass_dispatches (
    token TEXT PRIMARY KEY,
    run TEXT NOT NULL REFERENCES runs (handle) ON DELETE CASCADE,
    thread TEXT NOT NULL,
    state TEXT NOT NULL CHECK (state IN ('uncertain', 'queued', 'started', 'expired')),
    reserved_at TEXT NOT NULL,
    session TEXT,
    previous_session TEXT,
    previous_started_at TEXT,
    previous_finished_at TEXT
) STRICT;

CREATE INDEX pass_dispatches_run ON pass_dispatches (run);
CREATE UNIQUE INDEX pass_dispatches_pending ON pass_dispatches ((1))
WHERE state IN ('uncertain', 'queued');
