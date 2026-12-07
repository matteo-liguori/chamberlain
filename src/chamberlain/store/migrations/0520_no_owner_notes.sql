-- Owner notes left the viewer (Q5): the owner says it in chat. Their events go; the
-- user_notes table stays, unused.
DELETE FROM events WHERE kind = 'user.note';
