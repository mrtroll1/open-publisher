"""Claude spend for the admin: a summary every Monday and a warning when the week goes over the threshold."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta, timezone

from backend.config import LLM_WEEKLY_SPEND_ALERT_USD
from backend.infrastructure.llm_journal import cost_usd
from backend.infrastructure.repositories.postgres import DbGateway

_MOSCOW = timezone(timedelta(hours=3))
_WEEK = timedelta(days=7)
_SUMMARY_HOUR = 10  # Monday morning, Moscow time


def _tokens(n: int) -> str:
    if n >= 1_000_000:
        return f"{n / 1_000_000:.1f}M"
    return f"{n / 1000:.0f}K" if n >= 1000 else str(n)


def _model_line(row: dict) -> str:
    cost = cost_usd(row)
    price = f"≈ ${cost:.2f}" if cost is not None else "цена модели не задана"
    fresh = row["input_tokens"] + row["cache_creation_input_tokens"]
    return (
        f"• {row['model']}: {row['calls']} вызовов, {price} "
        f"(вход {_tokens(fresh)}, из кэша {_tokens(row['cache_read_input_tokens'])}, "
        f"выход {_tokens(row['output_tokens'])})"
    )


def _total(rows: list[dict]) -> float:
    return sum(cost_usd(row) or 0 for row in rows)


class LlmSpendMonitor:
    def __init__(self, db: DbGateway):
        self._db = db

    def run(self, now: datetime | None = None) -> dict:
        now = now or datetime.now(_MOSCOW)
        rows = self._db.llm_usage_since((now - _WEEK).astimezone(UTC).replace(tzinfo=None))
        total = _total(rows)
        summary = self._weekly_summary_due(now)
        if summary:
            self._db.create_notification("llm_usage_weekly", {"text": self._summary(rows, total)})
        alert = total > LLM_WEEKLY_SPEND_ALERT_USD and not self._db.notified_within(
            "llm_spend_alert", timedelta(days=1),
        )
        if alert:
            self._db.create_notification("llm_spend_alert", {"text": (
                f"⚠️ Расход Claude за 7 дней ≈ ${total:.2f} — больше порога ${LLM_WEEKLY_SPEND_ALERT_USD:.0f}.\n"
                + "\n".join(_model_line(row) for row in rows)
            )})
        return {"total_usd": round(total, 2), "summary": summary, "alert": alert}

    def _weekly_summary_due(self, now: datetime) -> bool:
        monday_morning = now.weekday() == 0 and now.hour >= _SUMMARY_HOUR
        return monday_morning and not self._db.notified_within("llm_usage_weekly", timedelta(days=6))

    @staticmethod
    def _summary(rows: list[dict], total: float) -> str:
        if not rows:
            return "📊 Расход Claude за 7 дней: вызовов не было."
        return f"📊 Расход Claude за 7 дней ≈ ${total:.2f}\n" + "\n".join(_model_line(row) for row in rows)
