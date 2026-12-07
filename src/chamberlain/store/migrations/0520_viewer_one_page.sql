-- Owner notes left the viewer (Q5): the owner says it in chat. Their events go; the
-- user_notes table stays, unused.
DELETE FROM events WHERE kind = 'user.note';
-- Pausing a schedule went with the viewer's Schedule page; a schedule paused there could never be
-- resumed, so it runs again. `enabled: false` in the profile is the off switch.
UPDATE schedules SET paused = 0 WHERE paused = 1;
