-- 018: registration funnel — one row each time a contractor reaches a registration step.
-- flow: registration (new contractor) | claim_stub | link (existing contractor binds Telegram) | change_type.
-- step: name_asked → duplicates_shown → code_asked → type_asked → data_asked → data_incomplete → completed | linked.

CREATE TABLE IF NOT EXISTS registration_steps (
    id BIGSERIAL PRIMARY KEY,
    telegram_id BIGINT NOT NULL,
    flow TEXT NOT NULL,
    step TEXT NOT NULL,
    contractor_type TEXT,
    contractor_id TEXT,
    completed BOOLEAN NOT NULL DEFAULT FALSE,
    details JSONB NOT NULL DEFAULT '{}',
    created_at TIMESTAMP NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_registration_steps_user ON registration_steps (telegram_id, created_at);
