-- 021: weekly knowledge watch (REP-125).
-- schema_snapshots: what the external databases looked like at each weekly check, as {table: {column: type}}.
--   The latest row of a database is what the next check is compared with. `draft` is the knowledge entry
--   proposed for the changes found; `described_at` — when the admin pressed the button (one press wins),
--   `knowledge_id` — the entry the draft became.
-- knowledge_watch_runs: when the watch ran, so that a restart does not run it again within the week.
-- knowledge_watch_reported: aged knowledge entries the admin has been shown, so that each is shown once
--   (again only if it was edited after that and aged anew).

CREATE TABLE IF NOT EXISTS schema_snapshots (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    db TEXT NOT NULL,
    tables JSONB NOT NULL,
    draft TEXT,
    described_at TIMESTAMPTZ,
    knowledge_id UUID,
    taken_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_schema_snapshots_db ON schema_snapshots (db, taken_at DESC);

CREATE TABLE IF NOT EXISTS knowledge_watch_runs (
    ran_at TIMESTAMPTZ PRIMARY KEY DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS knowledge_watch_reported (
    knowledge_id UUID PRIMARY KEY,
    reported_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
