"""Реестр возможностей не расходится с реальностью.

Новая команда, инструмент или кнопка не пройдут эти тесты, пока не описаны, —
а описанное попадает в /menu, /help, меню Telegram и контекст агента само.
Бот читаем как исходники (ast): aiogram в тестовом окружении нет.
"""

import ast
import asyncio
import inspect
import os
import re
import sys
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

os.environ.setdefault("TELEGRAM_BOT_TOKEN", "test-token")
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src", "client"))

from telegram_bot import backend_client
from telegram_bot import commands as bot_commands
from telegram_bot.commands import ADMIN, ALL, COMMANDS, CONTRACTOR, Command

from backend import interact
from backend.brain import capabilities, tools
from backend.brain.context import build_system_prompt
from backend.interact.contractor import MENU_ACTIONS, SCENARIOS, ContractorHandlers

SRC = Path(__file__).parent.parent / "src"
BOT = SRC / "client" / "telegram_bot"
HANDLER_FILES = sorted((BOT / "handlers").glob("*.py"))


# ── Реестры, собранные из исходников ─────────────────────────────────


def _is_command(decorator) -> bool:
    return isinstance(decorator, ast.Call) and getattr(decorator.func, "id", "") == "Command"


def _handlers(path: Path) -> list[ast.AsyncFunctionDef]:
    return [n for n in ast.parse(path.read_text()).body if isinstance(n, ast.AsyncFunctionDef)]


def _declared_commands() -> list[Command]:
    scope = {"Command": Command, "ADMIN": ADMIN, "ALL": ALL, "CONTRACTOR": CONTRACTOR}
    return [
        eval(compile(ast.Expression(d), str(path), "eval"), scope)
        for path in HANDLER_FILES for fn in _handlers(path) for d in fn.decorator_list if _is_command(d)
    ]


def _all_tools() -> list:
    """Каждый инструмент из backend.brain.tools, собранный на заглушках."""
    result = []
    for name in tools.__all__:
        factory = getattr(tools, name)
        if name == "make_query_db_tools":
            result.extend(factory({db: MagicMock() for db in ("republic_db", "redefine_db", "agent_db")}, MagicMock()))
        else:
            result.append(factory(*[MagicMock() for _ in inspect.signature(factory).parameters]))
    return result


DECLARED = _declared_commands()
TOOLS = _all_tools()


@pytest.fixture
def registry():
    """COMMANDS, каким его видит работающий бот."""
    COMMANDS.clear()
    for command in DECLARED:
        command(lambda *_: None)
    yield COMMANDS
    COMMANDS.clear()


# ── Команды бота ─────────────────────────────────────────────────────


def test_every_cmd_handler_is_a_described_command():
    undescribed = [
        f"{path.name}:{fn.name}" for path in HANDLER_FILES for fn in _handlers(path)
        if fn.name.startswith("cmd_") and not any(_is_command(d) for d in fn.decorator_list)
    ]
    assert not undescribed, f"Обработчики без @Command: {undescribed}"


def test_router_imports_every_module_that_declares_commands():
    router = (BOT / "router.py").read_text()
    for path in HANDLER_FILES:
        if any(_is_command(d) for fn in _handlers(path) for d in fn.decorator_list):
            assert f"telegram_bot.handlers.{path.stem} import" in router, f"{path.name} не импортирован — команды не появятся"


def test_command_names_are_unique():
    names = [c.name for c in DECLARED]
    assert len(names) == len(set(names))


@pytest.mark.parametrize("command", DECLARED, ids=lambda c: c.name)
def test_command_is_fully_described(command):
    assert re.fullmatch(r"[a-z0-9_]{1,32}", command.name)  # требование Telegram
    assert command.audience in (ALL, CONTRACTOR, ADMIN)
    assert command.group in ("", ALL, ADMIN)
    assert 0 < len(command.summary) <= 256  # лимит описания в меню Telegram
    assert command.returns
    if command.usage:
        assert command.example.startswith(f"/{command.name} "), "у команды с параметрами должен быть пример"


def test_menu_shows_each_role_exactly_its_commands(registry):
    admin_menu = bot_commands.menu(is_admin=True)
    contractor_menu = bot_commands.menu(is_admin=False)
    group_menu = bot_commands.menu(is_admin=False, in_group=True)
    for command in registry.values():
        assert command.line in admin_menu
        assert (command.line in contractor_menu) == (command.audience != ADMIN)
        assert (command.line in group_menu) == (command.group == ALL)


def test_help_gives_parameters_example_and_result(registry):
    text = bot_commands.help_text(registry["articles"])

    assert "/articles <имя> [YYYY-MM]" in text
    assert registry["articles"].example in text
    assert registry["articles"].returns in text


def test_commands_sent_to_backend_exist_as_tools():
    """backend_client.command("x") исполняет инструмент x — он должен существовать."""
    called = {
        name for path in HANDLER_FILES
        for name in re.findall(r'backend_client\.command\(\s*"(\w+)"', path.read_text())
    }
    assert called
    assert called <= {t.name for t in TOOLS}


@pytest.mark.parametrize("failure", [
    AsyncMock(side_effect=ConnectionError("backend is down")),
    AsyncMock(return_value=MagicMock(raise_for_status=MagicMock(side_effect=RuntimeError("404 Not Found")))),
], ids=["no connection", "http error"])
def test_menu_survives_backend_without_capabilities(failure):
    """/menu и /help зовут capabilities до кнопок подрядчика — сбой не должен их отменять."""
    with patch.object(backend_client, "_request_with_retry", failure):
        caps = asyncio.run(backend_client.capabilities("42", "42"))

    assert caps == {"role": "", "tools": [], "scenarios": []}


# ── Инструменты ассистента ───────────────────────────────────────────


def test_every_tool_factory_is_registered_in_wiring():
    wiring = (SRC / "backend" / "wiring.py").read_text()
    for name in tools.__all__:
        assert f"{name}(" in wiring, f"{name} не зарегистрирован в wiring.py"


@pytest.mark.parametrize("tool", TOOLS, ids=lambda t: t.name)
def test_tool_has_permissions_in_a_migration(tool):
    """Без строки в tool_permissions инструмент не виден никому (так было с get_invoices)."""
    migrations = (SRC / "backend" / "infrastructure" / "repositories" / "postgres" / "migrations").glob("*.sql")
    seeded = "".join(path.read_text() for path in migrations)
    row = f"('{tool.name}',"  # строка VALUES
    derived = f"INSERT INTO tool_permissions (tool_name, environment, allowed_roles)\nSELECT '{tool.name}',"
    assert row in seeded or derived in seeded, f"у {tool.name} нет прав: добавьте миграцию в tool_permissions"


@pytest.mark.parametrize("tool", TOOLS, ids=lambda t: t.name)
def test_tool_is_fully_described(tool):
    assert tool.description
    for name, schema in tool.parameters.get("properties", {}).items():
        assert schema.get("description"), f"параметр {name} без описания"
    if capabilities.nl_tools([tool]):
        assert tool.examples, "инструменту, доступному обычным текстом, нужны примеры запросов"
    if tool.slash_command:
        assert tool.slash_command in {c.name for c in DECLARED}, "slash_command указывает на несуществующую команду"


@pytest.mark.parametrize("tool", [t for t in TOOLS if t.nl_routable], ids=lambda t: t.name)
def test_router_can_fill_tool_arguments(tool):
    """Роутер либо отдаёт инструменту текст целиком (nl_param), либо выполняет его читающие действия."""
    properties = tool.parameters.get("properties", {})
    if tool.nl_param in properties or not properties:
        return
    assert tool.nl_actions, "инструменту с action нужны nl_actions — что роутер может выполнить сразу"
    assert tool.nl_actions <= set(properties["action"]["enum"])
    assert tool.nl_format, "результат прямого вызова нужно показать текстом — nl_format"


def test_router_prompt_mentions_only_routable_tools():
    template = (SRC / "backend" / "templates" / "chat" / "classify-command.md").read_text()
    routable = {t.name for t in TOOLS if t.nl_routable} | {"conversation"}
    assert set(re.findall(r"→ (\w+)", template)) <= routable


# ── Подрядчики: кнопки и сценарии ────────────────────────────────────


def test_every_menu_button_has_a_handler():
    assert len({a.key for a in MENU_ACTIONS}) == len(MENU_ACTIONS)
    for action in MENU_ACTIONS:
        assert action.label and action.what
        assert callable(getattr(ContractorHandlers, action.handler))


def test_every_scenario_is_a_real_interaction():
    assert set(SCENARIOS) <= set(interact._HANDLERS)


# ── Что получает агент и бот ─────────────────────────────────────────


def test_agent_context_lists_commands_tools_and_contractor_actions():
    section = capabilities.for_prompt(TOOLS, "/health — Проверить доступность сайтов и сервисов")
    prompt = build_system_prompt({}, "", "", capabilities=section)

    assert "/health — Проверить доступность сайтов и сервисов" in prompt
    for tool in capabilities.nl_tools(TOOLS):
        assert capabilities.tool_line(tool) in prompt
    for action in MENU_ACTIONS:
        assert action.label in prompt
    for scenario in SCENARIOS.values():
        assert scenario in prompt


def test_bot_gets_only_tools_reachable_by_plain_text():
    auth = MagicMock(role="editor", tools=TOOLS)

    result = capabilities.for_bot(auth)

    names = [t["name"] for t in result["tools"]]
    assert result["role"] == "editor"
    assert "health" in names and "republic_db" in names
    assert "budget" not in names  # только slash-команда
    assert result["scenarios"] == list(SCENARIOS.values())
