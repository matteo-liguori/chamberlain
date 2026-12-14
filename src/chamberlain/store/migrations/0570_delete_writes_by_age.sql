-- Finished operations and ended grants are deleted by age instead of first being compacted.
-- The guards now refuse to delete anything still live. The compacted_at columns stay unused.
DROP TRIGGER grants_no_delete;
CREATE TRIGGER grants_no_delete BEFORE DELETE ON grants
WHEN old.state IN ('proposed', 'active')
BEGIN
    SELECT RAISE(ABORT, 'a live grant is never deleted (G-2)');
END;

DROP TRIGGER operations_no_delete;
CREATE TRIGGER operations_no_delete BEFORE DELETE ON operations
WHEN old.state NOT IN ('confirmed', 'failed_clean', 'confirmed_absent', 'cancelled', 'abandoned',
                       'superseded', 'agent_reported')
BEGIN
    SELECT RAISE(ABORT, 'only a finished operation is deleted (W-25)');
END;
