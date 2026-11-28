-- A daily pass can settle only the review concerns offered in its own report outline.
CREATE TABLE report_review_offers (
    run      TEXT NOT NULL REFERENCES runs (handle) ON DELETE CASCADE,
    session  TEXT NOT NULL REFERENCES sessions (handle) ON DELETE CASCADE,
    finding  INTEGER NOT NULL REFERENCES review_findings (id) ON DELETE CASCADE,
    PRIMARY KEY (run, session, finding)
) STRICT;
