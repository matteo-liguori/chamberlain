-- The stages of a scheduled pass, decided when it was dispatched (runs/stages.py): JSON, or NULL
-- for a pass dispatched before stages existed.
ALTER TABLE pass_dispatches ADD COLUMN plan TEXT;
