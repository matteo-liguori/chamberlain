-- A daily report belongs to the first started pass on its profile-local day.
-- NULL report_day identifies pre-migration reports and version-1 layouts.
ALTER TABLE runs ADD COLUMN report_day TEXT;
ALTER TABLE runs ADD COLUMN report_zone TEXT;
ALTER TABLE runs ADD COLUMN report_owner TEXT REFERENCES runs (handle) ON DELETE SET NULL;
ALTER TABLE runs ADD COLUMN report_frozen_at TEXT;
ALTER TABLE runs ADD COLUMN report_kept_at TEXT;

CREATE UNIQUE INDEX runs_daily_report_owner ON runs (report_day) WHERE report_owner = handle;
CREATE INDEX runs_report_passes ON runs (report_owner);

-- Latest text and its author. The per-pass first keep time is also kept on the pass,
-- independently of newer edits, for settlement and the mark-read cutoff.
CREATE TABLE report_updates (
    owner      TEXT PRIMARY KEY REFERENCES runs (handle) ON DELETE CASCADE,
    artifact   TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    session    TEXT,
    pass_run   TEXT REFERENCES runs (handle) ON DELETE SET NULL
) STRICT;
