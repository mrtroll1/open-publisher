"""Что умеет бот — текстом, собранным из реестров, а не написанным вручную.

Источники: Tool (инструменты ассистента), MENU_ACTIONS и SCENARIOS (подрядчики),
slash-команды — их присылает бот из своего реестра telegram_bot/commands.py.
Потребители: системный контекст агента и /menu, /help в боте.
"""

from __future__ import annotations

from backend.brain.authorizer import AuthContext
from backend.brain.tool import Tool


def nl_tools(tools: list[Tool]) -> list[Tool]:
    """Инструменты, до которых можно дойти обычным текстом."""
    return [t for t in tools if t.nl_routable or t.conversational]


def tool_line(tool: Tool) -> str:
    summary = tool.description.split("\n")[0].split(". ")[0].rstrip(".")
    return f"{tool.name} — {summary}"


def tool_help(tool: Tool) -> str:
    lines = [tool.name, tool.description]
    properties = tool.parameters.get("properties", {})
    if properties:
        lines.append("Параметры:")
        lines.extend(f"  {name} — {schema.get('description', '')}" for name, schema in properties.items())
    lines.append("Примеры: " + ", ".join(f"«{e}»" for e in tool.examples))
    if tool.slash_command:
        lines.append(f"Команда: /{tool.slash_command}")
    return "\n".join(lines)


def _contractor():
    from backend.interact import contractor  # noqa: PLC0415 — interact импортирует wiring, а тот — brain
    return contractor


def contractor_lines() -> list[str]:
    buttons = [f"Кнопка «{a.label}» в /menu — {a.what}" for a in _contractor().MENU_ACTIONS]
    return [*buttons, *_contractor().SCENARIOS.values()]


def for_bot(auth: AuthContext) -> dict:
    """Всё, чего бот не знает сам, для /menu и /help."""
    return {
        "role": auth.role,
        "tools": [{"name": t.name, "line": tool_line(t), "help": tool_help(t)} for t in nl_tools(auth.tools)],
        "scenarios": list(_contractor().SCENARIOS.values()),
    }


def for_prompt(tools: list[Tool], commands: str) -> str:
    """Раздел системного контекста: что доступно собеседнику в этом чате."""
    parts = [
        "Это полный список того, что доступно собеседнику в этом чате. На вопросы «что ты умеешь» "
        "и «как сделать X» отвечай только по нему и предлагай конкретную команду; "
        "не обещай того, чего здесь нет. Подробности о команде: /help <команда>.",
    ]
    parts.append("Команды бота:\n" + commands)
    tool_lines = [tool_line(t) for t in nl_tools(tools)]
    if tool_lines:
        parts.append("Мои инструменты (вызываю сам, когда просят обычным текстом):\n" + "\n".join(tool_lines))
    parts.append("Подрядчикам (авторам, редакторам) без команд:\n" + "\n".join(contractor_lines()))
    return "\n\n".join(parts)
