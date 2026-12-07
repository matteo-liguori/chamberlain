-- A held draft is edited in place: its hash may change while the operation still waits.
DROP TRIGGER operations_intent_immutable;
CREATE TRIGGER operations_intent_immutable BEFORE UPDATE OF intent_sha256 ON operations
WHEN new.intent_sha256 <> old.intent_sha256 AND old.state <> 'proposed'
BEGIN
    SELECT RAISE(ABORT, 'an operation''s intent hash changes only while it is proposed (W-1)');
END;
