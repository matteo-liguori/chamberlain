-- What the owner does to restore a source that needs sign-in (the connector's fix text), kept
-- with its health so `doctor`, the report and the viewer can say it. NULL for any other state.
ALTER TABLE source_health ADD COLUMN fix TEXT;
