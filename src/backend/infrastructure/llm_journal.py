"""What Claude costs and when it fails: token usage of every call goes to run_logs, failures go to the admin."""

from __future__ import annotations

import logging
import uuid
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import timedelta

from backend.config import LLM_ALERT_INTERVAL_MINUTES, LLM_PRICES_USD_PER_MTOK

logger = logging.getLogger(__name__)

USAGE = "llm_usage"  # run_logs.type
TOKEN_FIELDS = ("input_tokens", "output_tokens", "cache_read_input_tokens", "cache_creation_input_tokens")

_FAILURES = {
    "billing": "Anthropic не принимает запросы: закончился баланс или сработал лимит расходов. Бот не отвечает, пока баланс не пополнен.",
    "rate_limit": "Anthropic отвечает 429: упёрлись в лимит запросов или токенов.",
    "unavailable": "Anthropic недоступен: ошибка сервера или сети.",
}

_db = None  # set once at startup; until then nothing is recorded (tests, scripts)
_run_log: ContextVar[Callable[[str, dict], None] | None] = ContextVar("llm_run_log", default=None)


def connect(db) -> None:
    global _db  # noqa: PLW0603
    _db = db


@contextmanager
def attributed_to(log: Callable[[str, dict], None]) -> Iterator[None]:
    """Calls made inside belong to one agent run: their usage is written through the run's own log."""
    token = _run_log.set(log)
    try:
        yield
    finally:
        _run_log.reset(token)


def record_usage(call: str, response) -> None:
    """Best effort: an answer already paid for is not lost because the journal could not be written."""
    try:
        content = {"call": call, "model": response.model, "stop_reason": response.stop_reason,
                   **{f: getattr(response.usage, f, None) or 0 for f in TOKEN_FIELDS}}
        log = _run_log.get()
        if log:
            log(USAGE, content)
        elif _db:
            _db.log_run_step(str(uuid.uuid4()), 0, USAGE, content)
    except Exception:
        logger.exception("Could not record LLM usage")


def report_failure(kind: str, detail: str) -> None:
    """Tell the admin, at most once per LLM_ALERT_INTERVAL_MINUTES for each kind of failure.

    Best effort: if the database is down too, the caller still gets the plain "service unavailable" error.
    """
    if not _db:
        return
    try:
        _db.notify_once(f"llm_{kind}", {"text": f"⚠️ {_FAILURES[kind]}\n{detail[:300]}"},
                        timedelta(minutes=LLM_ALERT_INTERVAL_MINUTES))
    except Exception:
        logger.exception("Could not report the LLM failure to the admin")


def cost_usd(row: dict) -> float | None:
    """Estimated cost of token counts for row["model"]; None when the model's price is not known."""
    price = next((p for prefix, p in LLM_PRICES_USD_PER_MTOK.items() if row["model"].startswith(prefix)), None)
    if price is None:
        return None
    input_price, output_price, cache_read_price = price
    # Cache writes (5-minute entries, the only kind used here) are billed at 1.25 of the input price.
    return (
        row["input_tokens"] * input_price
        + row["cache_read_input_tokens"] * cache_read_price
        + row["cache_creation_input_tokens"] * input_price * 1.25
        + row["output_tokens"] * output_price
    ) / 1_000_000
