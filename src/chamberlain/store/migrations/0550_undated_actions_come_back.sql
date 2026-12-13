-- An open action of the agent's own with no due date and no snooze never came back by itself,
-- so something the owner cared about could go quiet. Each now gets a check date three days out.
UPDATE actions SET snooze_until = strftime('%Y-%m-%dT%H:%M:%SZ', 'now', '+3 days')
WHERE state = 'open' AND for_owner = 0 AND due_at IS NULL AND snooze_until IS NULL;
