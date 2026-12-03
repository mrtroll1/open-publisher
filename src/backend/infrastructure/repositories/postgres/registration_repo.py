"""Registration funnel repository — which registration step each contractor reached."""

from __future__ import annotations

import json

from backend.infrastructure.repositories.postgres.base import BasePostgresRepo


class RegistrationRepo(BasePostgresRepo):

    def log_registration_step(self, telegram_id: int, flow: str, step: str, *,  # noqa: PLR0913
                              contractor_type: str | None = None, contractor_id: str | None = None,
                              completed: bool = False, details: dict | None = None) -> None:
        with self._cursor() as cur:
            cur.execute(
                """INSERT INTO registration_steps
                       (telegram_id, flow, step, contractor_type, contractor_id, completed, details)
                   VALUES (%s, %s, %s, %s, %s, %s, %s)""",
                (telegram_id, flow, step, contractor_type, contractor_id, completed,
                 json.dumps(details or {}, ensure_ascii=False)),
            )
