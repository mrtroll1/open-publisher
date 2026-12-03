"""Knowledge watch repository — schema snapshots, weekly runs, aged knowledge, failing tool steps."""

from __future__ import annotations

import json
from datetime import datetime

from backend.infrastructure.repositories.postgres.base import BasePostgresRepo
from backend.infrastructure.repositories.postgres.knowledge_repo import DIGEST_DOMAIN


class WatchRepo(BasePostgresRepo):

    # ── Weekly runs ──

    def last_knowledge_watch(self) -> datetime | None:
        with self._cursor() as cur:
            cur.execute("SELECT MAX(ran_at) FROM knowledge_watch_runs")
            return cur.fetchone()[0]

    def mark_knowledge_watch(self) -> None:
        with self._cursor() as cur:
            cur.execute("INSERT INTO knowledge_watch_runs DEFAULT VALUES")

    # ── Schema snapshots ──

    def latest_schema_snapshot(self, db: str) -> dict | None:
        """{table: {column: type}} as last seen, None before the first check."""
        with self._cursor() as cur:
            cur.execute("SELECT tables FROM schema_snapshots WHERE db = %s ORDER BY taken_at DESC LIMIT 1", (db,))
            row = cur.fetchone()
            return row[0] if row else None

    def save_schema_snapshot(self, db: str, tables: dict, draft: str | None = None) -> str:
        with self._cursor() as cur:
            cur.execute(
                "INSERT INTO schema_snapshots (db, tables, draft) VALUES (%s, %s, %s) RETURNING id",
                (db, json.dumps(tables), draft),
            )
            return str(cur.fetchone()[0])

    def get_schema_snapshot(self, snapshot_id: str) -> dict | None:
        with self._cursor() as cur:
            cur.execute("SELECT db, draft, knowledge_id FROM schema_snapshots WHERE id = %s", (snapshot_id,))
            row = cur.fetchone()
        if not row:
            return None
        return {"db": row[0], "draft": row[1], "knowledge_id": str(row[2]) if row[2] else None}

    def mark_schema_described(self, snapshot_id: str, knowledge_id: str) -> None:
        with self._cursor() as cur:
            cur.execute("UPDATE schema_snapshots SET knowledge_id = %s WHERE id = %s", (knowledge_id, snapshot_id))

    # ── Digest sources ──

    def list_aged_knowledge(self, months: int, since: datetime | None) -> list[dict]:
        """Active entries last touched more than `months` ago.

        With `since` (the previous run) — only those that crossed that age after it:
        an entry is reported once, not every week.
        """
        with self._cursor() as cur:
            cur.execute(
                """SELECT id, domain, title, content
                   FROM units_of_knowledge
                   WHERE is_active = TRUE AND (expires_at IS NULL OR expires_at > NOW())
                         AND domain <> %s
                         AND COALESCE(updated_at, created_at) < NOW() - make_interval(months => %s)
                         AND (%s::timestamptz IS NULL
                              OR COALESCE(updated_at, created_at) >= %s::timestamptz - make_interval(months => %s))
                   ORDER BY COALESCE(updated_at, created_at)""",
                (DIGEST_DOMAIN, months, since, since, months),
            )
            return [{"id": str(r[0]), "domain": r[1], "title": r[2], "content": r[3]} for r in cur.fetchall()]

    def list_tool_errors(self, tools: list[str], days: int) -> list[dict]:
        """Steps of the last `days` days where one of `tools` returned or raised an error."""
        with self._cursor() as cur:
            cur.execute(
                """SELECT run_id, content->>'tool', COALESCE(content->'result'->>'error', content->>'error')
                   FROM run_logs
                   WHERE created_at > NOW() - make_interval(days => %s)
                         AND type IN ('tool_result', 'tool_error')
                         AND content->>'tool' = ANY(%s)
                         AND COALESCE(content->'result'->>'error', content->>'error') IS NOT NULL
                   ORDER BY created_at""",
                (days, tools),
            )
            return [{"run_id": str(r[0]), "tool": r[1], "error": r[2]} for r in cur.fetchall()]
