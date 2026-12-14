-- Operation states 13 to 9 (docs/designmap/proposals/roadmap/docs/d1/states.md): prepared folds
-- into authorised, dispatched and reconciling into uncertain with their lease, confirmed_absent
-- into failed_clean. The CHECK constraint keeps the old names, so older code still reads rows.
DROP TRIGGER operations_terminal_is_final;

UPDATE operations SET state = 'authorised' WHERE state = 'prepared';
UPDATE operations SET state = 'uncertain' WHERE state IN ('dispatched', 'reconciling');
UPDATE operations
SET state = 'failed_clean',
    receipt_json = json_set(receipt_json, '$.summary.state', 'failed_clean')
WHERE state = 'confirmed_absent';

CREATE TRIGGER operations_terminal_is_final BEFORE UPDATE OF state ON operations
WHEN old.state IN ('confirmed', 'failed_clean', 'cancelled', 'abandoned', 'superseded',
                   'agent_reported')
     AND new.state <> old.state
BEGIN
    SELECT RAISE(ABORT, 'a terminal operation state is final (W-6)');
END;

DROP TRIGGER operations_no_delete;
CREATE TRIGGER operations_no_delete BEFORE DELETE ON operations
WHEN old.state NOT IN ('confirmed', 'failed_clean', 'cancelled', 'abandoned', 'superseded',
                       'agent_reported')
BEGIN
    SELECT RAISE(ABORT, 'only a finished operation is deleted (W-25)');
END;
