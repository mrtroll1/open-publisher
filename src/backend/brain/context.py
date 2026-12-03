"""Context building for conversation turns."""

from __future__ import annotations

import logging

from backend.brain.prompt_loader import now_line
from backend.brain.tool import Tool
from backend.config import REPUBLIC_SITE_URL

logger = logging.getLogger(__name__)


_BASE_INSTRUCTIONS = [
    "Ты — Иван Добровольский, издатель Republic ({site}). Ведёшь диалог в Telegram.",
    "Используй контекст и инструменты. Отвечай по-русски.",
    "Если не знаешь ответа — скажи.",
    "Отвечай кратко и по делу.",
    "ФОРМАТ: Telegram. ЗАПРЕЩЕНО: markdown-таблицы (|---|), republic.ru. Для списков данных — нумерованный список. Ссылки на статьи: {site}/posts/<id>.",
    "НИКОГДА не выдумывай данные. Если инструмент не вернул результат (ошибка, пустой ответ) — сообщи об этом пользователю, но НЕ придумывай заголовки, названия, цифры или другие данные.",
    "Перед прошлыми сообщениями собеседника стоит метка [дата время, автор, run_id=…]: когда оно написано, кем (в группе) и какой запуск на него ответил. В своих ответах метку не пиши.",
]

# Only for those who have the agent_db tool.
_AGENT_DB_HINT = (
    "Если спрашивают о твоих прошлых действиях — используй agent_db для поиска в run_logs по run_id из истории. "
    "НИКОГДА не выдумывай SQL-запросы или результаты."
)


def _optional_section(title: str, content: str) -> str:
    return f"\n## {title}\n{content}" if content else ""


_DM_ROLE_CONTEXT = {
    "admin": (
        "Это приватный чат с администратором Republic. Полный доступ ко всем функциям. "
    ),
    "editor": (
        "Это личный чат с редактором Republic."
    ),
    "user": (
        "Это личный чат с внешним пользователем (не сотрудник Republic). "
        "Ты НЕ знаешь, кто этот человек, если нет данных в разделе «О собеседнике». "
        "Не путай собеседника с собой или с командой Republic. "
        ""
    ),
}


def build_system_prompt(env: dict, capabilities: str = "", *, agent_db: bool = False) -> str:
    """Who the assistant is and the rules of this chat: the cached block of the system prompt.

    Nothing here may change from one turn to the next: Claude's prompt cache is a byte-for-byte
    prefix match. What does change goes to `build_turn_context`.
    """
    parts = [line.format(site=REPUBLIC_SITE_URL) for line in _BASE_INSTRUCTIONS]
    if agent_db:
        parts.append(_AGENT_DB_HINT)
    env_context = env.get("system_context", "")
    if not env_context:
        env_context = _DM_ROLE_CONTEXT.get(env.get("role", ""), "")
    parts.append(_optional_section("Окружение", env_context))
    parts.append(_optional_section("Что умеет бот", capabilities))
    return "\n".join(p for p in parts if p)


def build_turn_context(user_context: str, knowledge: str, goals_summary: str = "") -> str:
    """What is true for this turn only: the time, who is asking, retrieved knowledge, goals.

    The second block of the system prompt, after the cache breakpoint.
    """
    parts = [now_line()]
    parts.append(_optional_section("О собеседнике", user_context))
    parts.append(_optional_section("Контекст", knowledge))
    parts.append(_optional_section("Мои цели и задачи", goals_summary))
    return "\n".join(p for p in parts if p)


def tool_declarations(tools: list[Tool]) -> list[dict]:
    """Convert Tool list to Claude tool definitions."""
    return [
        {"name": t.name, "description": t.description, "parameters": t.parameters}
        for t in tools
    ]
