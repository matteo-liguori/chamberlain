-- An exact send can wait for the owner's confirmation without creating a card or action.
ALTER TABLE grants ADD COLUMN hold_for_owner INTEGER NOT NULL DEFAULT 0 CHECK (hold_for_owner IN (0, 1));
