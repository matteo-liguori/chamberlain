ALTER TABLE grants ADD COLUMN monthly_expires_at TEXT;

DROP TRIGGER grants_immutable;
CREATE TRIGGER grants_immutable BEFORE UPDATE ON grants
WHEN old.state <> 'proposed' AND new.compacted_at IS old.compacted_at AND (
        new.kind <> old.kind
     OR new.source_id <> old.source_id
     OR new.content_sha256 <> old.content_sha256
     OR new.scope_json IS NOT old.scope_json
     OR new.granted_at IS NOT old.granted_at
     OR ((new.expires_at IS NOT old.expires_at
          OR new.monthly_expires_at IS NOT old.monthly_expires_at) AND NOT (
         old.kind = 'standing' AND old.state = 'active' AND new.state = 'active'
         AND old.granted_at IS NOT NULL AND old.confirmed_via IS 'human_viewer'
         AND old.scope_json IS NOT NULL AND (
             (old.expires_at IS NOT NULL AND old.monthly_expires_at IS NULL
              AND new.expires_at IS NULL AND new.review_at IS NULL
              AND new.monthly_expires_at IS old.expires_at)
             OR (old.expires_at IS NULL AND new.expires_at IS NOT NULL
                 AND (old.monthly_expires_at IS NULL OR new.expires_at IS old.monthly_expires_at)
                 AND new.monthly_expires_at IS NULL AND new.review_at IS NOT NULL)
         ))))
BEGIN
    SELECT RAISE(ABORT, 'grant fields are immutable once active (G-3)');
END;

ALTER TABLE actions ADD COLUMN permission_grant TEXT;

CREATE UNIQUE INDEX actions_open_permission_grant
    ON actions(permission_grant)
    WHERE state = 'open' AND permission_grant IS NOT NULL;
