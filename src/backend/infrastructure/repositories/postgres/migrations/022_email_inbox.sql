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

-- Letters the admin has already decided on stay unread in Gmail when the draft was rejected:
-- without this the first poll would draft them again. A stored letter with no decided draft —
-- the agent failed on it, or its draft was lost with a restart — is left out and handled anew.
INSERT INTO email_inbox (uid, status, outcome)
SELECT DISTINCT m.metadata->>'uid', 'processed', 'backfill'
FROM messages m
WHERE m.environment = 'email' AND m.metadata->>'direction' = 'inbound'
  AND m.metadata->>'uid' IS NOT NULL
  AND COALESCE(m.metadata->>'email_message_id', '') <> ''
  AND EXISTS (
      SELECT 1 FROM messages d
      WHERE d.environment = 'email' AND d.metadata->>'task' = 'SUPPORT_ANSWER'
        AND d.metadata->>'status' IN ('APPROVED', 'REJECTED')
        AND jsonb_typeof(d.metadata->'input_message_ids') = 'array'
        AND d.metadata->'input_message_ids' ? (m.metadata->>'email_message_id')
  )
ON CONFLICT DO NOTHING;
