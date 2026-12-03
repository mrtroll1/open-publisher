"""SQL tools: the model writes the query itself, sees Postgres errors and can look the schema up."""

from __future__ import annotations

import json
import logging

from backend.brain.tool import Tool, ToolContext
from backend.infrastructure.gateways.query_gateway import describe_schema, select_limited

logger = logging.getLogger(__name__)

MAX_ROWS = 100
MAX_CELL = 500  # characters of one value when there are several rows
MAX_CHARS = 20_000  # of the whole answer; one row may spend it all on its values
MAX_FAILURES = 4  # the model reads the Postgres error and fixes the query, so it gets more tries than other tools

_HOW_TO = (
    "В sql — один запрос SELECT или WITH для PostgreSQL, написанный тобой. Таблицы и колонки бери из знаний о базе "
    "или из describe_schema, не угадывай. Ответ: {rows, row_count, truncated, cells_truncated}. "
    f"Строк не больше {MAX_ROWS}, ответ не длиннее {MAX_CHARS} символов: truncated = true значит, что строк больше — "
    "агрегируй в самом запросе или сузь условие. "
    f"cells_truncated = true — длинные значения обрезаны (до {MAX_CELL} символов, если строк несколько) и помечены "
    "полной длиной: целый текст бери запросом одной строки и одной колонки, продолжение — substring(колонка from N). "
    "Ответ {error} — текст ошибки Postgres: исправь запрос и вызови ещё раз. "
    "Точка с запятой внутри запроса запрещена, даже в строке."
)

_DB_DESCRIPTIONS = {
    "republic_db": (
        "SQL-запрос к основной базе Republic (posts, authors, posts_authors, tags, user_comments, users). "
        "Заголовки, тексты, авторы и журналы статей — здесь; прочтения — в redefine_db.read_stats"
    ),
    "redefine_db": (
        "SQL-запрос к базе Redefine (\"user\", subscription, payment_transaction, tribute_subscription, tribute_payment, "
        "read_stats — прочтения статей, но самих статей в этой базе нет). "
        "Число подписчиков, новые, ушедшие, отток и поступления — инструментом subscribers, не этим.\n"
        "Грабли: таблица \"user\" — всегда в двойных кавычках; read_stats.article_id — varchar "
        "(article_id = '117753' или article_id::int); read_stats.article_authors — json, не jsonb "
        "(json_array_elements); статьи по заголовку, тексту или автору ищут отдельным запросом к republic_db "
        "(posts.id), join между базами невозможен; сутки и месяцы — по Москве: (колонка at time zone 'Europe/Moscow')"
    ),
    "agent_db": (
        "SQL-запрос к внутренней базе агента "
        "(messages, units_of_knowledge, users, environments, run_logs, tool_permissions)"
    ),
}

_DB_EXAMPLES = {
    "republic_db": ["сколько статей вышло в ноябре?", "топ-10 статей по комментариям за неделю"],
    "redefine_db": ["сколько платежей прошло вчера?", "кто из подписчиков читал больше всех в ноябре?"],
    "agent_db": ["что ты делал в прошлом запуске?", "сколько записей в базе знаний?"],
}


def _run_sql(gateway, args: dict) -> dict:
    sql = args.get("sql")
    if not sql:
        return {"error": "Нужен параметр sql: запрос SELECT или WITH"}
    try:
        rows, truncated = select_limited(gateway, sql, MAX_ROWS)
    except Exception as e:
        logger.warning("Query failed: %s | SQL: %s", e, sql)
        return {"error": str(e)}
    # Dates, decimals and uuids become strings here, the same for the model and for run_logs.
    rows, cells_truncated, dropped = _fit(json.loads(json.dumps(rows, ensure_ascii=False, default=str)))
    return {"rows": rows, "row_count": len(rows), "truncated": truncated or dropped,
            "cells_truncated": cells_truncated}


def _clip(value, limit: int):
    """A long string or json value cut to `limit` characters, saying how long it was."""
    text = json.dumps(value, ensure_ascii=False) if isinstance(value, dict | list) else value
    if not isinstance(text, str) or len(text) <= limit:
        return value
    return f"{text[:limit]}… [обрезано, всего {len(text)} символов]"


def _fit(rows: list[dict]) -> tuple[list[dict], bool, bool]:
    """Rows that fit the answer: (rows, some value was cut, rows were dropped from the end)."""
    if not rows:
        return [], False, False
    limit = MAX_CELL if len(rows) > 1 else max(MAX_CELL, MAX_CHARS // max(1, len(rows[0])))
    fitted, cells_truncated, size = [], False, 0
    for row in rows:
        clipped = {column: _clip(value, limit) for column, value in row.items()}
        size += len(json.dumps(clipped, ensure_ascii=False))
        if fitted and size > MAX_CHARS:
            return fitted, cells_truncated, True
        fitted.append(clipped)
        cells_truncated = cells_truncated or clipped != row
    return fitted, cells_truncated, False


def _sql_tool(db_name: str, gateway) -> Tool:
    return Tool(
        name=db_name,
        description=f"{_DB_DESCRIPTIONS.get(db_name, f'SQL-запрос к базе данных {db_name}')}.\n{_HOW_TO}",
        parameters={
            "type": "object",
            "properties": {
                "sql": {"type": "string", "description": "Запрос SELECT или WITH для PostgreSQL"},
                "purpose": {"type": "string", "description": "Зачем этот запрос — одна короткая фраза, для журнала"},
            },
            "required": ["sql", "purpose"],
        },
        fn=lambda args, _ctx: _run_sql(gateway, args),
        permissions={},
        examples=_DB_EXAMPLES.get(db_name, [f"вопрос к данным {db_name}"]),
        nl_routable=False,
        conversational=True,
        max_failures=MAX_FAILURES,
    )


def _may_query(db, db_name: str, ctx: ToolContext) -> bool:
    """The schema of a database is shown to those who may query it."""
    allowed = db.get_permissions_for_env(ctx.env.get("name", "")).get(db_name, [])
    return "*" in allowed or ctx.user.get("role", "user") in allowed


def _describe(gateways: dict, db, args: dict, ctx: ToolContext) -> dict:
    db_name, table = args["db"], args.get("table")
    if db_name not in gateways or not _may_query(db, db_name, ctx):
        return {"error": f"База {db_name} недоступна"}
    try:
        schema = describe_schema(gateways[db_name], table)
    except Exception as e:
        logger.warning("describe_schema(%s, %s) failed: %s", db_name, table, e)
        return {"error": str(e)}
    if not table:
        return {"db": db_name, "tables": list(schema)}
    if table not in schema:
        return {"error": f"В {db_name} нет таблицы {table}. Список таблиц — describe_schema без table"}
    return {"db": db_name, "table": table, "columns": schema[table]}


def _describe_schema_tool(gateways: dict, db) -> Tool:
    return Tool(
        name="describe_schema",
        description=(
            "Какие таблицы есть в базе и какие колонки у таблицы — из information_schema, как есть сейчас. "
            "Без table — список таблиц базы; с table — её колонки с типами. "
            "Вызывай перед SQL-запросом к таблице, колонок которой нет в знаниях, и когда Postgres ответил, "
            "что таблицы или колонки не существует."
        ),
        parameters={
            "type": "object",
            "properties": {
                "db": {"type": "string", "enum": sorted(gateways), "description": "База данных"},
                "table": {"type": "string", "description": "Имя таблицы; без него вернётся список таблиц"},
            },
            "required": ["db"],
        },
        fn=lambda args, ctx: _describe(gateways, db, args, ctx),
        permissions={},
        examples=["покажи все таблицы в базе Republic", "какие колонки в таблице post_tags?"],
        nl_routable=False,
        conversational=True,
    )


def make_query_db_tools(gateways: dict, db) -> list[Tool]:
    """One SQL tool per database (gateways: {tool name: read-only gateway}) plus describe_schema.

    db — the agent's own DbGateway: describe_schema asks it who may query which database.
    """
    return [*(_sql_tool(name, gw) for name, gw in gateways.items()), _describe_schema_tool(gateways, db)]
