-- 020: weekly Claude spend is summed from run_logs rows of type 'llm_usage' on every monitor tick.

CREATE INDEX IF NOT EXISTS idx_run_logs_llm_usage ON run_logs(created_at) WHERE type = 'llm_usage';
