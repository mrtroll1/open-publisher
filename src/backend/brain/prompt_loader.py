"""Load LLM prompt templates from disk."""

from datetime import datetime, timedelta, timezone
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent
_TEMPLATES = _ROOT / "templates"
MOSCOW = timezone(timedelta(hours=3))  # reports count days and months in Moscow time; no DST there


def now_line() -> str:
    """The first line of every prompt: one clock for all of them."""
    return f"Текущая дата и время: {datetime.now(MOSCOW).strftime('%Y-%m-%d %H:%M')} (Europe/Moscow)"


def load_template(name: str, replacements: dict[str, str] | None = None) -> str:
    text = (_TEMPLATES / name).read_text(encoding="utf-8")
    text = f"{now_line()}\n\n" + text
    for key, val in (replacements or {}).items():
        text = text.replace(f"{{{{{key}}}}}", val)
    return text
