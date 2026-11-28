-- Owner notes tied to a card stay pending until acknowledged or withdrawn.
CREATE TABLE user_notes_new (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    text        TEXT NOT NULL,
    state       TEXT NOT NULL DEFAULT 'open' CHECK (state IN ('open', 'withdrawn', 'acknowledged')),
    created_at  TEXT NOT NULL,
    card        TEXT REFERENCES cards (handle) ON DELETE CASCADE,
    CHECK (
        (card IS NULL AND length(text) BETWEEN 1 AND 150 AND state <> 'acknowledged')
        OR (card IS NOT NULL AND length(text) BETWEEN 1 AND 2000)
    )
) STRICT;

INSERT INTO user_notes_new (id, text, state, created_at)
SELECT id, text, state, created_at FROM user_notes;
DROP TABLE user_notes;
ALTER TABLE user_notes_new RENAME TO user_notes;

CREATE INDEX user_notes_state ON user_notes (state, created_at);
CREATE INDEX user_notes_pending_card ON user_notes (card, id)
WHERE card IS NOT NULL AND state = 'open';
