-- Old decisions lack the author needed to authorize a post-report read mark.
ALTER TABLE mail_seen ADD COLUMN decided_session TEXT;

-- The first report saves the eligible rows and the tick attaches a write before dispatch.
ALTER TABLE mail_seen ADD COLUMN report_read_run TEXT REFERENCES runs (handle) ON DELETE SET NULL;
ALTER TABLE mail_seen ADD COLUMN report_read_operation TEXT;
CREATE INDEX mail_seen_report_reads ON mail_seen (report_read_run)
    WHERE report_read_run IS NOT NULL;
