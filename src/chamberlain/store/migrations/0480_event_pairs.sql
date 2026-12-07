-- The agent's decision about two calendar events (identities as in event_labels, a < b): they are
-- the same event, or were checked and do not clash. Nothing about either event is changed.
CREATE TABLE event_pairs (
    a           TEXT NOT NULL CHECK (length(a) = 64),
    b           TEXT NOT NULL CHECK (length(b) = 64),
    kind        TEXT NOT NULL CHECK (kind IN ('same', 'no_clash')),
    reason      TEXT NOT NULL,
    last_day    TEXT NOT NULL,
    decided_at  TEXT NOT NULL,
    PRIMARY KEY (a, b)
) STRICT;
