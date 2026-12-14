-- The audit log becomes a plain append-only log: the hash chain and its checkpoint go. Rows stay
-- unchangeable; old ones are deleted by age.
DROP TRIGGER audit_log_guarded_delete;
ALTER TABLE audit_log DROP COLUMN prev_hash;
ALTER TABLE audit_log DROP COLUMN hash;
DELETE FROM system_state WHERE key IN ('writes.audit_checkpoint_hash', 'writes.audit_head');
