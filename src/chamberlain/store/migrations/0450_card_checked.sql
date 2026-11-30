-- When each card was last checked: any write to it, or a recorded keep decision. The upkeep
-- rotation picks the open cards checked longest ago. Seeded from the last update so the first
-- pass is not flooded; `review_at` stays in the schema but nothing schedules from it any more.
ALTER TABLE cards ADD COLUMN checked_at TEXT;
UPDATE cards SET checked_at = updated_at;
-- Old review dates would show in the viewer as "review due" for ever; the rotation replaces them.
UPDATE cards SET review_at = NULL WHERE over_cap = 0;
CREATE INDEX cards_checked ON cards (state, checked_at);
