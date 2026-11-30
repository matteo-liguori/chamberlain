-- Lasting facts (who people are, which mailbox is for what): looked up when needed, never carried
-- in the instruction file. One row per subject and field; setting it again replaces the value.
CREATE TABLE facts (
    handle      TEXT PRIMARY KEY,
    subject     TEXT NOT NULL CHECK (length(subject) BETWEEN 1 AND 80),
    field       TEXT NOT NULL CHECK (length(field) BETWEEN 1 AND 60),
    value       TEXT NOT NULL CHECK (length(value) BETWEEN 1 AND 400),
    updated_at  TEXT NOT NULL,
    updated_by  TEXT NOT NULL
) STRICT;

CREATE UNIQUE INDEX facts_key ON facts (subject COLLATE NOCASE, field COLLATE NOCASE);
CREATE INDEX facts_updated ON facts (updated_at);
