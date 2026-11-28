-- Keep the simulated result and a body-free summary until the rehearsal is reset.
-- The original operation can be compacted and removed during normal housekeeping.
CREATE TABLE rehearsal_writes (
    id INTEGER PRIMARY KEY,
    operation TEXT NOT NULL UNIQUE,
    kind TEXT NOT NULL,
    source TEXT NOT NULL,
    summary_json TEXT NOT NULL,
    receipt_json TEXT NOT NULL,
    at TEXT NOT NULL
) STRICT;
