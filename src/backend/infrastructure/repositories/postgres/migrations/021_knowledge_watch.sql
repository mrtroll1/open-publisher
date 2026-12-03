-- 021: weekly knowledge watch (REP-125).
-- schema_snapshots: what the external databases looked like at each weekly check, as {table: {column: type}}.
--   The latest row of a database is what the next check is compared with. `draft` is the knowledge entry
--   proposed for the changes found, `knowledge_id` — the entry it became once the admin pressed the button.
-- knowledge_watch_runs: when the watch ran, so that a restart does not run it again within the week.

CREATE TABLE IF NOT EXISTS schema_snapshots (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    db TEXT NOT NULL,
    tables JSONB NOT NULL,
    draft TEXT,
    knowledge_id UUID,
    taken_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_schema_snapshots_db ON schema_snapshots (db, taken_at DESC);

CREATE TABLE IF NOT EXISTS knowledge_watch_runs (
    ran_at TIMESTAMPTZ PRIMARY KEY DEFAULT NOW()
);
