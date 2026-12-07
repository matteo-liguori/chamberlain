-- D1: a send, or a calendar change that tells someone else, needs the owner's approval in the
-- viewer or a standing permission. The agent's own evidence approves nothing any more, so a
-- proposal that waited for it now waits for the owner; a send among them becomes a held draft,
-- so it shows in Needs you.
UPDATE grants SET hold_for_owner = 1
WHERE state = 'proposed' AND kind = 'one_off' AND requirement = 'agent_evidence'
  AND EXISTS (SELECT 1 FROM operations o WHERE o.source_id = grants.source_id
              AND o.intent_sha256 = grants.content_sha256 AND o.kind = 'mail.send'
              AND o.state = 'proposed');
UPDATE grants SET requirement = 'human_confirmation'
WHERE state = 'proposed' AND requirement = 'agent_evidence';
-- D9: there is no monthly review. Its open work items go, as owner notes' did in 0520.
DELETE FROM events WHERE kind = 'grant.review_due';
