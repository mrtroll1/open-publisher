"""Реестр slash-команд — источник правды для роутера, /menu, /help, меню Telegram и контекста агента.

Команда описывается один раз, декоратором над своим обработчиком:

    @Command("articles", ADMIN, "Статьи контрагента за месяц", returns="список публикаций",
             usage="<имя> [YYYY-MM]", example="/articles Иванов 2026-11", group=ALL)
    async def cmd_articles(message, state): ...

Без декоратора команда не существует: роутер вызывает только то, что есть в COMMANDS.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

ALL, CONTRACTOR, ADMIN = "all", "contractor", "admin"

_AUDIENCE_TITLES = {ALL: "Для всех", CONTRACTOR: "Подрядчикам", ADMIN: "Администратору"}


@dataclass
class Command:
    name: str
    audience: str  # кто вызывает в личном чате: ALL, CONTRACTOR или ADMIN (администратору доступно всё)
    summary: str  # что делает — одна строка
    returns: str  # что придёт в ответ
    usage: str = ""  # параметры: <обязательный> [необязательный]
    example: str = ""
    group: str = ""  # кто вызывает в групповом чате: "" — никто, ALL или ADMIN
    handler: Callable | None = None

    def __call__(self, handler: Callable) -> Callable:
        self.handler = handler
        COMMANDS[self.name] = self
        return handler

    @property
    def line(self) -> str:
        return f"/{self.name} {self.usage}".rstrip() + f" — {self.summary}"

    def allowed(self, *, is_admin: bool, in_group: bool = False) -> bool:
        audience = self.group if in_group else self.audience
        return bool(audience) and (audience != ADMIN or is_admin)


COMMANDS: dict[str, Command] = {}


def available(*, is_admin: bool, in_group: bool = False) -> list[Command]:
    """Команды, доступные пользователю: сначала общие, потом для подрядчиков, потом администраторские."""
    allowed = [c for c in COMMANDS.values() if c.allowed(is_admin=is_admin, in_group=in_group)]
    return sorted(allowed, key=lambda c: list(_AUDIENCE_TITLES).index(c.audience))


def menu(*, is_admin: bool, in_group: bool = False) -> str:
    """Команды, доступные пользователю, по строке на каждую."""
    commands = available(is_admin=is_admin, in_group=in_group)
    if in_group:
        return "\n".join(c.line for c in commands)
    sections = []
    for audience, title in _AUDIENCE_TITLES.items():
        lines = [c.line for c in commands if c.audience == audience]
        if lines:
            sections.append(f"{title}:\n" + "\n".join(lines))
    return "\n\n".join(sections)


def help_text(command: Command) -> str:
    lines = [command.line]
    if command.example:
        lines.append(f"Пример: {command.example}")
    lines.append(f"В ответ: {command.returns}")
    lines.append(f"Кому: {_AUDIENCE_TITLES[command.audience].lower()}")
    if command.group:
        lines.append(f"В групповых чатах: {_AUDIENCE_TITLES[command.group].lower()}")
    return "\n".join(lines)
