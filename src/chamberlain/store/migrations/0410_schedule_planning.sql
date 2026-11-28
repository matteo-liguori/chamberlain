-- Only an observation by the new planner can establish a history boundary.
ALTER TABLE schedules ADD COLUMN last_planned_at TEXT;
