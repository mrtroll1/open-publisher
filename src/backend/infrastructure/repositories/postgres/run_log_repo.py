"""Run log repository — stores LLM and tool call traces per run."""

from __future__ import annotations

import json
from datetime import datetime

from backend.infrastructure.repositories.postgres.base import BasePostgresRepo


class RunLogRepo(BasePostgresRepo):

    def log_run_step(self, run_id: str, step: int, type: str, content: dict) -> str:
        with self._cursor() as cur:
            cur.execute(
                """INSERT INTO run_logs (run_id, step, type, content)
                   VALUES (%s, %s, %s, %s)
                   RETURNING id""",
                (run_id, step, type, json.dumps(content, default=str)),
            )
            return str(cur.fetchone()[0])

    def llm_usage_since(self, since: datetime) -> list[dict]:
        """Token totals per model over the `llm_usage` steps written from `since` (naive UTC) on."""
        with self._cursor() as cur:
            cur.execute(
                """SELECT content->>'model' AS model, count(*) AS calls,
                          coalesce(sum((content->>'input_tokens')::bigint), 0) AS input_tokens,
                          coalesce(sum((content->>'output_tokens')::bigint), 0) AS output_tokens,
                          coalesce(sum((content->>'cache_read_input_tokens')::bigint), 0) AS cache_read_input_tokens,
                          coalesce(sum((content->>'cache_creation_input_tokens')::bigint), 0)
                              AS cache_creation_input_tokens
                   FROM run_logs
                   WHERE type = 'llm_usage' AND created_at >= %s
                   GROUP BY 1 ORDER BY 1""",
                (since,),
            )
            columns = [d[0] for d in cur.description]
            return [dict(zip(columns, row, strict=True)) for row in cur.fetchall()]
