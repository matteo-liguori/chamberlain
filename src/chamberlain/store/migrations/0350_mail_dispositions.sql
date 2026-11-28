ALTER TABLE mail_seen ADD COLUMN disposition TEXT
    CHECK (disposition IN ('linked', 'handled', 'dismissed', 'legacy_handled'));
ALTER TABLE mail_seen ADD COLUMN decided_at TEXT;
ALTER TABLE mail_seen ADD COLUMN deferred INTEGER NOT NULL DEFAULT 0 CHECK (deferred IN (0, 1));

UPDATE mail_seen SET disposition = 'legacy_handled'
    WHERE triaged = 1 AND (sent = 0 OR delivered_event IS NOT NULL);
