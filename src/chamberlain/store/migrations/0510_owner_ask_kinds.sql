-- An owner action is a reminder (one "OK, seen" button) or a question (an answer box).
-- It only means something while for_owner = 1; existing owner actions are questions.
ALTER TABLE actions ADD COLUMN ask TEXT NOT NULL DEFAULT 'question' CHECK (ask IN ('reminder', 'question'));
