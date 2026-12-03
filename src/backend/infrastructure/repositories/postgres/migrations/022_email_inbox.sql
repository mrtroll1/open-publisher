-- 022: The support inbox tracks letters by Gmail id, not by arrival time (REP-95).
-- A poll takes every unread letter of the last days and skips the ones listed here as processed.
-- A failed letter stays 'failed' and is retried after retry_at.

CREATE TABLE IF NOT EXISTS email_inbox (
    uid        TEXT PRIMARY KEY,           -- Gmail message id
    status     TEXT NOT NULL,              -- processed | failed
    outcome    TEXT,                       -- tech_support | editorial | ignored | backfill
    attempts   INT NOT NULL DEFAULT 0,     -- failed attempts
    last_error TEXT,
    retry_at   TIMESTAMPTZ,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- Letters the bot has already taken stay unread in Gmail until answered: without this the first
-- poll would draft them all again.
INSERT INTO email_inbox (uid, status, outcome)
SELECT DISTINCT metadata->>'uid', 'processed', 'backfill'
FROM messages
WHERE environment = 'email' AND metadata->>'direction' = 'inbound' AND metadata->>'uid' IS NOT NULL
ON CONFLICT DO NOTHING;
