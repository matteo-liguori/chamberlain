-- Track which pass first put a currently open action in front of the owner.
ALTER TABLE actions ADD COLUMN owner_ask_run TEXT REFERENCES runs (handle) ON DELETE SET NULL;
CREATE INDEX actions_owner_ask_run ON actions (owner_ask_run) WHERE owner_ask_run IS NOT NULL;

-- A completed pass is evaluated once. Record the claim before handing off to Windows.
ALTER TABLE runs ADD COLUMN owner_toast_checked_at TEXT;
