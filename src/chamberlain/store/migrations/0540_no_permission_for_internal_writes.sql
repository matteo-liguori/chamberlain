-- D1: filing, trash, mark read and drafts need no permission, so the harness no longer asks the
-- owner for one (the read-state and clean-up grants, or an agent's own). A proposal for such
-- writes only still waiting would sit in Needs you for nothing: it lapses. Active and suspended
-- rows are left as they are.
UPDATE grants SET state = 'lapsed', ended_at = strftime('%Y-%m-%dT%H:%M:%SZ', 'now')
WHERE state = 'proposed' AND kind = 'standing' AND scope_json IS NOT NULL
  AND NOT EXISTS (
      SELECT 1 FROM json_each(grants.scope_json, '$.intent_kinds') k
      WHERE k.value IN ('mail.send', 'calendar.create', 'calendar.respond', 'outside.action'));
