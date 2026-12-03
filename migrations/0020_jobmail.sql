-- Gmail messages the job-mail scan has already read for Tailor, so each email is read once. Only the Gmail id and
-- what came of it are kept: never the sender, subject or text.
CREATE TABLE jobmail_seen (
    message_id text        PRIMARY KEY,
    outcome    text        NOT NULL,   -- no_match | none | received | created | duplicate | not_forward | refused
    seen_at    timestamptz NOT NULL DEFAULT now()
);
